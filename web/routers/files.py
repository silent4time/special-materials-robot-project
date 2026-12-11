"""📤 ورود فایل‌ها (web) — same 4 inputs, same permission (file_inputs) and the SAME pipeline as
the bot: services.file_upload.process_upload (stock update / monthly consumption) and
services.main_goal_persist (production photo OCR / unified sequence log, via /reports/main-goal).
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse

from bot.activity import resolve_display_name
from config import UPLOAD_DIR
from db.models import Database
from services import file_guides
from services import file_upload
from services import inbound_report as inbound_svc
from services import permissions as perm
from web.deps import get_db, require_feature
from web.templating import render

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/files", tags=["files"])

_FLASH = "web_flash:"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def set_flash(db: Database, user: dict, **kw) -> None:
    db.set_setting(_FLASH + str(user["bale_user_id"]), json.dumps({k: v for k, v in kw.items() if v}, ensure_ascii=False))


def pop_flash(db: Database, user: dict) -> dict:
    key = _FLASH + str(user["bale_user_id"])
    raw = db.get_setting(key)
    if not raw:
        return {}
    db.clear_setting(key)
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def actor_fa(user: dict) -> str:
    return f"{resolve_display_name(user)} ({user['bale_user_id']})"


async def run_excel_upload(db: Database, user: dict, upload: UploadFile, pending: str, *, origin: str | None,
                           allow_rate_loss: bool = False):
    """Save the browser upload exactly where the bot saves Bale downloads, then run the shared pipeline."""
    name = (upload.filename or "").strip()
    if not name.lower().endswith(".xlsx"):
        return file_upload.UploadOutcome(ok=False, kind="ext", pending=pending,
                                         text=f"فقط .xlsx پذیرفته می‌شود. (دریافت شد: {name or 'بدون‌نام'})")
    session = db.get_or_create_session(user["bale_user_id"])
    dest = UPLOAD_DIR / str(user["bale_user_id"]) / str(session["id"]) / f"{pending}.xlsx"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as fh:
        shutil.copyfileobj(upload.file, fh)
    return file_upload.process_upload(db, user, dest, pending, session=session, upload_origin=origin,
                                      actor_fa=actor_fa(user), allow_rate_loss=allow_rate_loss)


def _page(request: Request, db: Database, user: dict, *, status_code: int = 200, **kw):
    ctx = {
        "user": user,
        "inputs": [(k, file_guides.TITLES.get(k, k)) for k in file_guides.MAIN_INPUTS],
        "latest_inbound": inbound_svc.latest_report(db),
        **pop_flash(db, user),
        **{k: v for k, v in kw.items() if v is not None},
    }
    return render(request, "files.html", ctx, status_code=status_code)


@router.get("")
@router.get("/")
async def files_page(request: Request, user=Depends(require_feature(perm.FILE_INPUTS)), db: Database = Depends(get_db)):
    return _page(request, db, user)


async def _excel(request, db, user, file, pending, *, notice: str | None = None):
    out = await run_excel_upload(db, user, file, pending, origin="upload")
    if not out.ok:
        return _page(request, db, user, error=out.text, status_code=400)
    inbound = out.inbound_report if (out.inbound_report or {}).get("id") else None
    summary = out.text
    if out.unit_alert:
        summary = out.text + "\n\n" + out.unit_alert["text"]
        _notify_unit_alert(db, out.unit_alert, user)
    if out.missing_alert:
        summary = summary + "\n\n" + out.missing_alert["text"]
        _notify_unit_alert(db, out.missing_alert, user)
    if out.approval_requests or out.completion_alert:
        file_upload.notify_outcome(db, out, user)
    headline = notice or f"✅ «{file_guides.TITLES.get(pending, pending)}» ثبت شد."
    return _page(request, db, user, message=headline, summary=summary, new_inbound=inbound)


def _notify_unit_alert(db: Database, alert: dict, user: dict) -> None:
    """Web upload: same warning on the page + Bale message to uploader and owner/manager."""
    try:
        from bot.bale_api import BaleClient
        from config import BALE_BOT_TOKEN
        from services.unit_mismatch import send_alert

        if not BALE_BOT_TOKEN.strip():
            return
        client = BaleClient()
        try:
            send_alert(client, db, alert, uploader=str(user["bale_user_id"]))
        finally:
            client.close()
    except Exception:  # noqa: BLE001
        pass


@router.post("/stock")
async def upload_stock(request: Request, file: UploadFile = File(...),
                       user=Depends(require_feature(perm.FILE_INPUTS)), db: Database = Depends(get_db)):
    """«📥 به‌روزرسانی موجودی انبار» — stock-only merge + new known-code ids + inbound report."""
    return await _excel(request, db, user, file, "product_inventory", notice=file_upload.DAILY_STOCK_OK_FA)


_MONTHLY_JOBS: dict[str, dict] = {}
_MONTHLY_JOBS_LOCK = threading.Lock()
_MONTHLY_LOCK = threading.Lock()  # one batch at a time (shared منبع اصلی / monthly tables)
_MONTHLY_WAIT_S = 20.0  # small uploads answer in the same request; big ones get a progress page


def _monthly_job_run(job: dict, db: Database, user: dict, saved: list, zips: list, base: Path) -> None:
    from services import monthly_batch as mb

    try:
        with _MONTHLY_LOCK:
            job["status"] = "running"
            files, bad = mb.expand_inputs(saved, base / "zip_members")
            job["total"] = len(files) + len(bad)

            def prog(done: int, total: int) -> None:
                job["done"], job["total"] = done, max(total, job.get("total") or 0)

            res = mb.process_files(db, user, files, actor_fa=actor_fa(user), upload_origin="upload",
                                   pre_rejected=bad, progress=prog)
            approval = None
            for out in res.outcomes:
                if out.pending != "monthly_consumption":
                    if (out.inbound_report or {}).get("id"):
                        job["inbound"] = out.inbound_report
                    if out.unit_alert:
                        _notify_unit_alert(db, out.unit_alert, user)
                    if out.missing_alert:
                        _notify_unit_alert(db, out.missing_alert, user)
                    if out.approval_requests or out.completion_alert:
                        file_upload.notify_outcome(db, out, user)
                elif out.approval_requests or out.completion_alert:
                    approval = out  # only the newest «محل استفاده» request is live
            if approval is not None:
                file_upload.notify_outcome(db, approval, user)
            job["summary"] = mb.summary_fa(db, res)
            job["ok_count"], job["count"] = res.ok_count, len(res.items)
            job["status"] = "done"
    except Exception as exc:  # noqa: BLE001
        from services import user_errors

        logger.exception("web monthly batch failed")
        job["summary"] = user_errors.error_fa("پردازش فایل‌های مصرف ماهیانه ناموفق بود", exc)
        job["ok_count"], job["count"] = 0, 0
        job["status"] = "done"
    finally:
        for z in zips:
            Path(z).unlink(missing_ok=True)


def _monthly_job_page(request: Request, db: Database, user: dict, job: dict, job_id: str):
    from services import monthly_batch as mb

    if job.get("status") != "done":
        done, total = int(job.get("done") or 0), int(job.get("total") or 0)
        msg = (f"⏳ پردازش فایل‌های «مصرف ماهیانه» ادامه دارد — {mb.fa(done)} از {mb.fa(total) if total else '…'} فایل. "
               "این صفحه هر ۵ ثانیه خودکار به‌روز می‌شود؛ می‌توانید صبر کنید یا بعداً به همین صفحه برگردید.")
        return _page(request, db, user, message=msg, refresh_url=f"/files/monthly/job/{job_id}")
    if not job.get("ok_count"):
        return _page(request, db, user, error=job.get("summary") or "هیچ فایلی ثبت نشد.", status_code=400)
    headline = (f"✅ «{file_guides.TITLES.get('monthly_consumption', 'مصرف ماهیانه')}» — "
                f"{mb.fa(job['ok_count'])} فایل از {mb.fa(job['count'])} ثبت شد.")
    return _page(request, db, user, message=headline, summary=job.get("summary"), new_inbound=job.get("inbound"))


@router.post("/monthly")
async def upload_monthly(request: Request, file: list[UploadFile] = File(...),
                         user=Depends(require_feature(perm.FILE_INPUTS)), db: Database = Depends(get_db)):
    """«📥 مصرف ماهیانه اقلام» — v1.7.23: one or many files (several years) or a .zip, same
    shared pipeline as the bot (``services.monthly_batch``), oldest year/month processed first.
    Runs in a worker thread (≈ ½ min per file): answers in-request when quick, otherwise
    redirects to a self-refreshing progress page."""
    from services import monthly_batch as mb

    uploads = [f for f in (file or []) if f is not None and (f.filename or "").strip()]
    if not uploads:
        return _page(request, db, user, error="هیچ فایلی انتخاب نشده است.", status_code=400)
    session = db.get_or_create_session(user["bale_user_id"])
    base = UPLOAD_DIR / str(user["bale_user_id"]) / str(session["id"])
    saved: list[tuple[str, Path]] = []
    zips: list[Path] = []
    for up in uploads:
        name = (up.filename or "").strip()
        dest = mb.unique_raw_path(base, "incoming")
        if mb.is_zip_name(name):
            dest = dest.with_suffix(".zip")
            zips.append(dest)
        with dest.open("wb") as fh:
            shutil.copyfileobj(up.file, fh)
        saved.append((name, dest))
    job_id = uuid.uuid4().hex[:16]
    job = {"status": "queued", "uid": str(user["bale_user_id"]), "done": 0, "total": len(saved), "t": time.time()}
    with _MONTHLY_JOBS_LOCK:
        for k in [k for k, v in _MONTHLY_JOBS.items() if time.time() - v.get("t", 0) > 6 * 3600]:
            _MONTHLY_JOBS.pop(k, None)
        _MONTHLY_JOBS[job_id] = job
    th = threading.Thread(target=_monthly_job_run, args=(job, db, user, saved, zips, base),
                          daemon=True, name=f"monthly-{job_id}")
    th.start()
    waited = 0.0
    while th.is_alive() and waited < _MONTHLY_WAIT_S:
        await asyncio.sleep(0.25)
        waited += 0.25
    if job.get("status") == "done":
        return _monthly_job_page(request, db, user, job, job_id)
    return RedirectResponse(f"/files/monthly/job/{job_id}", status_code=303)


@router.get("/monthly/job/{job_id}")
async def monthly_job(request: Request, job_id: str, user=Depends(require_feature(perm.FILE_INPUTS)),
                      db: Database = Depends(get_db)):
    job = _MONTHLY_JOBS.get(job_id)
    if not job or job.get("uid") != str(user["bale_user_id"]):
        return _page(request, db, user, error="این نوبت آپلود پیدا نشد (ممکن است سرویس وب بازراه‌اندازی شده باشد). "
                                              "وضعیت فایل بخش‌ها را در «📊 خلاصه مصرف ماهیانه» ببینید.", status_code=404)
    return _monthly_job_page(request, db, user, job, job_id)


@router.get("/inbound/{report_id}.{ext}")
async def inbound_file(report_id: int, ext: str, user=Depends(require_feature(perm.FILE_INPUTS, perm.REPORT_INBOUND)),
                       db: Database = Depends(get_db)):
    """The bot sends the inbound report to the uploader right after a stock upload; web = same files."""
    report = inbound_svc.get_report(db, report_id)
    if not report or ext not in {"pdf", "xlsx"}:
        return RedirectResponse("/files", status_code=303)
    pdf, xlsx = inbound_svc.build_report_files(db, report)
    path = Path(pdf if ext == "pdf" else xlsx)
    return FileResponse(path, media_type="application/pdf" if ext == "pdf" else _XLSX, filename=path.name)
