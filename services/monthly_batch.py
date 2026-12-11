"""v1.7.23 — multi-file / multi-year «مصرف ماهیانه» upload (bot + web share this module).

* any number of section files (بیلت 4-13 / بلوم 4-12 / اسلب 4-11) of one or more years, or a
  ``.zip`` holding them, are accepted in one go;
* each file is checked first (Total / mixed files are refused with the v1.7.22 message,
  unreadable files are reported) and the accepted ones are processed **oldest year/month
  first** through the SAME pipeline as a single upload (``services.file_upload.process_upload``),
  so the newest file always ends up as the latest data and nothing overwrites a newer month;
* every file gets its own unique raw path (two files sent back-to-back never clash);
* a Persian summary lists, per file: بخش، سال، ماه‌ها، تعداد ردیف، or why it was skipped — plus
  the per-year coverage table of the three sections.
"""
from __future__ import annotations

import logging
import shutil
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

logger = logging.getLogger(__name__)

PENDING = "monthly_consumption"
MAX_FILES = 60
MAX_ZIP_BYTES = 200 * 1024 * 1024
_FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_SEC_ORDER = {"billet": 0, "bloom": 1, "slab": 2}


def fa(n: Any) -> str:
    return str(n).translate(_FA)


@dataclass
class FileResult:
    name: str
    status: str  # ok | rejected | error | redirected
    section: str | None = None
    year: int | None = None
    months: list[int] = field(default_factory=list)
    rows: int | None = None
    message: str = ""
    warning: str = ""


@dataclass
class BatchResult:
    items: list[FileResult] = field(default_factory=list)
    outcomes: list[Any] = field(default_factory=list)  # successful UploadOutcome objects

    @property
    def ok_count(self) -> int:
        return sum(1 for i in self.items if i.status in ("ok", "redirected"))

    @property
    def years(self) -> list[int]:
        return sorted({int(i.year) for i in self.items if i.year and i.status == "ok"})


def is_zip_name(name: str) -> bool:
    return (name or "").lower().endswith(".zip")


def is_xlsx_name(name: str) -> bool:
    return (name or "").lower().endswith(".xlsx")


def unique_raw_path(base_dir: Path, stem: str = PENDING) -> Path:
    base_dir = Path(base_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    return base_dir / f"{stem}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.xlsx"


def expand_inputs(items: Iterable[tuple[str, Path]], work_dir: Path) -> tuple[list[tuple[str, Path]], list[FileResult]]:
    """(display name, path) list → .xlsx files to process (zip members extracted) + early rejects."""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    files: list[tuple[str, Path]] = []
    bad: list[FileResult] = []
    for name, path in items:
        name = (name or Path(path).name or "").strip() or "بدون‌نام"
        if is_zip_name(name):
            try:
                with zipfile.ZipFile(path) as zf:
                    members = [m for m in zf.infolist() if not m.is_dir()]
                    total = sum(m.file_size for m in members)
                    if total > MAX_ZIP_BYTES:
                        bad.append(FileResult(name, "rejected", message="حجم فایل فشرده پس از بازشدن بیش از حد مجاز است."))
                        continue
                    found = 0
                    for m in members:
                        base = Path(m.filename).name
                        if m.filename.startswith("__MACOSX") or base.startswith("~$") or base.startswith("."):
                            continue
                        if not is_xlsx_name(base):
                            bad.append(FileResult(f"{name} ← {base}", "rejected", message="فقط فایل .xlsx داخل فایل فشرده خوانده می‌شود."))
                            continue
                        dest = unique_raw_path(work_dir, "zip_member")
                        with zf.open(m) as src, dest.open("wb") as out:
                            shutil.copyfileobj(src, out)
                        files.append((f"{name} ← {base}", dest))
                        found += 1
                    if not found and not any(b.name.startswith(name) for b in bad):
                        bad.append(FileResult(name, "rejected", message="داخل فایل فشرده هیچ فایل .xlsx نبود."))
            except zipfile.BadZipFile:
                bad.append(FileResult(name, "rejected", message="فایل فشرده خراب است یا باز نشد."))
            continue
        if not is_xlsx_name(name):
            bad.append(FileResult(name, "rejected", message="فقط .xlsx (یا فایل فشردهٔ .zip شامل .xlsx) پذیرفته می‌شود."))
            continue
        files.append((name, Path(path)))
    if len(files) > MAX_FILES:
        for name, _p in files[MAX_FILES:]:
            bad.append(FileResult(name, "rejected", message=f"در هر نوبت حداکثر {fa(MAX_FILES)} فایل پردازش می‌شود."))
        files = files[:MAX_FILES]
    return files, bad


def peek(path: Path) -> dict[str, Any]:
    """Section / year / last month without touching the database."""
    from services import monthly_sections as msec

    try:
        det = msec.detect_section(path)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}
    year = det.get("year")
    if not year:
        try:
            parsed = msec.parse_dashboard(path)
            year = (parsed or {}).get("year")
        except Exception:  # noqa: BLE001
            year = None
    return {"section": det.get("section"), "year": year, "last_month": det.get("last_month"),
            "warning": det.get("warning") or ""}


def process_files(db: Any, user: dict, files: list[tuple[str, Path]], *, actor_fa: str,
                  upload_origin: str | None = "upload", pre_rejected: list[FileResult] | None = None,
                  progress: Any = None) -> BatchResult:
    """Run the shared single-file pipeline for every file, oldest year/month first."""
    from config import UPLOAD_DIR
    from services import file_upload
    from services import monthly_sections as msec

    res = BatchResult(items=list(pre_rejected or []))
    planned: list[tuple[tuple, str, Path, dict]] = []
    for idx, (name, path) in enumerate(files):
        info = peek(path)
        if info.get("error"):
            res.items.append(FileResult(name, "error", message="فایل خوانده نشد (اکسل معتبر نیست)."))
            continue
        if info.get("section") == msec.TOTAL:
            res.items.append(FileResult(name, "rejected", section=msec.TOTAL, year=info.get("year"),
                                        message=msec.REJECT_TOTAL_FA.split("\n")[0]))
            continue
        key = (int(info.get("year") or 9999), int(info.get("last_month") or 0),
               _SEC_ORDER.get(info.get("section") or "", 9), idx)
        planned.append((key, name, Path(path), info))
    planned.sort(key=lambda t: t[0])
    uid = str(user["bale_user_id"])
    for _key, name, path, info in planned:
        session = db.get_or_create_session(uid)
        dest = unique_raw_path(Path(UPLOAD_DIR) / uid / str(session["id"]))
        try:
            if Path(path).resolve() != dest.resolve():
                shutil.copy2(path, dest)
            out = file_upload.process_upload(db, user, dest, PENDING, session=session,
                                             upload_origin=upload_origin, actor_fa=actor_fa)
        except Exception as exc:  # noqa: BLE001
            logger.exception("monthly batch file failed: %s", name)
            from services import user_errors

            res.items.append(FileResult(name, "error", section=info.get("section"), year=info.get("year"),
                                        message=user_errors.error_fa("پردازش فایل ناموفق بود", exc)))
            continue
        if not out.ok:
            first = (out.text or "").strip().split("\n")[0]
            res.items.append(FileResult(name, "rejected" if out.kind == "monthly_total" else "error",
                                        section=info.get("section"), year=info.get("year"), message=first))
            continue
        res.outcomes.append(out)
        if out.pending != PENDING:
            res.items.append(FileResult(name, "redirected", rows=out.kept_rows,
                                        message="قالب موجودی انبار داشت و به‌عنوان به‌روزرسانی موجودی ثبت شد."))
            continue
        ms = out.monthly_sections or {}
        res.items.append(FileResult(
            name, "ok", section=ms.get("section") or info.get("section"), year=ms.get("year") or info.get("year"),
            months=[int(m) for m in ms.get("months") or []], rows=out.kept_rows,
            warning=(ms.get("warning") or "").strip(),
            message="" if ms.get("section") else "بخش تشخیص داده نشد؛ فقط «ریز اطلاعات» استفاده می‌شود."))
        if progress is not None:
            try:
                progress(len(res.items), len(files) + len(pre_rejected or []))
            except Exception:  # noqa: BLE001
                pass
    for _name, p in files:  # extracted zip members were copied to the session folder
        if Path(p).name.startswith("zip_member_"):
            Path(p).unlink(missing_ok=True)
    return res


def _months_fa(months: list[int]) -> str:
    if not months:
        return "—"
    from services.data_months import month_name_fa

    ms = sorted(set(months))
    try:
        if len(ms) == 1:
            return month_name_fa((0, ms[0])).split()[0]
        return f"{month_name_fa((0, ms[0])).split()[0]} تا {month_name_fa((0, ms[-1])).split()[0]} ({fa(len(ms))} ماه)"
    except Exception:  # noqa: BLE001
        return f"{fa(ms[0])} تا {fa(ms[-1])}"


def item_line(i: int, it: FileResult) -> str:
    from services import monthly_sections as msec

    sec = msec.SECTION_FA.get(it.section or "", "نامشخص") if it.section else "نامشخص"
    if it.section == msec.TOTAL:
        sec = "مجموع (Total)"
    if it.status == "ok":
        line = (f"{fa(i)}) ✅ {it.name}\n   بخش: {sec} | سال: {fa(it.year or '—')} | ماه‌ها: {_months_fa(it.months)}"
                f" | ردیف: {fa(it.rows if it.rows is not None else '—')}")
        if it.message:
            line += f"\n   ℹ {it.message}"
        if it.warning:
            line += f"\n   ⚠ {it.warning}"
        return line
    if it.status == "redirected":
        return f"{fa(i)}) ↪ {it.name}\n   {it.message}"
    icon = "⛔" if it.status == "rejected" else "❌"
    extra = f" (بخش: {sec}، سال: {fa(it.year)})" if it.year else ""
    return f"{fa(i)}) {icon} {it.name}{extra}\n   {it.message}"


def coverage_fa(db: Any, years: Iterable[int]) -> str:
    from services import monthly_sections as msec

    ys = sorted({int(y) for y in years if y})
    if not ys:
        return ""
    lines = ["وضعیت فایل بخش‌ها در هر سال:"]
    for y in ys:
        cells = []
        for s in msec.SECTIONS:
            rec = msec.file_for(db, s, y)
            cells.append(f"{msec.SECTION_FA[s]} {'✅' if rec else '⛔'}")
        lines.append(f"• {fa(y)}: " + " | ".join(cells))
    return "\n".join(lines)


def summary_fa(db: Any, result: BatchResult, *, title: str = "📊 نتیجهٔ آپلود چندفایلی مصرف ماهیانه") -> str:
    n = len(result.items)
    ok = result.ok_count
    bad = n - ok
    head = f"{title}\nفایل‌ها: {fa(n)} | ثبت‌شده: {fa(ok)} | ردشده/خطا: {fa(bad)}"
    body = "\n".join(item_line(i, it) for i, it in enumerate(result.items, 1))
    cov = coverage_fa(db, result.years)
    tail = ("\nترتیب پردازش: از قدیمی‌ترین سال/ماه به جدیدترین؛ آپلود دوبارهٔ همان بخش و ماه جایگزین می‌شود."
            if ok > 1 else "")
    return "\n\n".join(x for x in (head, body, cov) if x) + tail
