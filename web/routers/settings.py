"""تنظیم ورود وب + ویرایش منبع اصلی (shared services.main_source)."""
from __future__ import annotations

from services import user_errors

import shutil
import tempfile
from pathlib import Path

import pandas as pd
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from auth.rbac import role_label
from bot.activity import log_activity
from bot.jalali import format_month_year
from db.models import Database
from excel.processor import (
    ExcelValidationError,
    extract_and_save_clean,
    load_excel,
    merge_clean_frames,
)
from services import main_source as main_source_svc
from services import main_source_approvals as msa
from web.auth_web import set_credential
from services import permissions as perm
from web.deps import get_db, require_admin_web, require_catalog_admin, require_feature
from web.templating import render

router = APIRouter(prefix="/settings", tags=["settings"])


def _main_source_context(
    db: Database,
    user: dict,
    *,
    message: str | None = None,
    error: str | None = None,
) -> dict:
    frame = main_source_svc.load_primary_frame(db, bale_user_id=user["bale_user_id"])
    preview = []
    row_count = 0
    if frame is not None and not frame.empty:
        row_count = int(len(frame))
        preview = frame.head(40).fillna("").to_dict(orient="records")
    return {
        "user": user,
        "row_count": row_count,
        "preview": preview,
        "columns": list(main_source_svc.INVENTORY_COLUMNS),
        "labels": main_source_svc.FIELD_LABELS_FA,
        "message": message,
        "error": error,
        "is_approver": msa.is_approver(user),
        "pending_requests": msa.list_pending(db) if msa.is_approver(user) else [],
        "needs_approval": msa.needs_approval(user),
        "category_codes": db.list_category_codes(active_only=True),
        "can_edit": perm.can(user, perm.MAIN_SOURCE_EDIT),
        "rates_review": None,
        "completion_items": _completion_items(db, user),
    }


def _completion_items(db: Database, user: dict) -> list[dict]:
    """v1.7.20 «🆕 تکمیل رکوردهای جدید» (same list as the bot button)."""
    if not perm.can(user, perm.MAIN_SOURCE_EDIT):
        return []
    try:
        from services import source_completion as sc

        items = sc.list_pending(db)
        for it in items:
            it["missing_fa"] = "، ".join(main_source_svc.FIELD_LABELS_FA.get(c, c) for c in it.get("missing") or [])
        return items
    except Exception:  # noqa: BLE001
        return []


@router.get("/web-login")
async def web_login_settings(
    request: Request,
    user=Depends(require_admin_web),
    db: Database = Depends(get_db),
):
    return render(
        request,
        "settings_web.html",
        {
            "user": user,
            "users": db.list_users(active_only=True),
            "credentials": db.list_web_credentials(),
            "role_label": role_label,
            "message": None,
            "error": None,
        },
    )


@router.post("/web-login")
async def web_login_save(
    request: Request,
    user=Depends(require_admin_web),
    db: Database = Depends(get_db),
    bale_user_id: str = Form(...),
    username: str = Form(...),
    password: str = Form(...),
):
    error = None
    message = None
    try:
        target = db.get_user(bale_user_id)
        if not target or not target.get("active"):
            raise KeyError("کاربر بله یافت نشد.")
        set_credential(
            db,
            bale_user_id=bale_user_id,
            username=username,
            password=password,
        )
        message = (
            f"✅ ورود وب برای «{target.get('display_name') or bale_user_id}» "
            f"(نقش: {role_label(target.get('role') or '')}) با نام کاربری «{username.strip()}» تنظیم شد."
        )
    except (KeyError, ValueError) as exc:
        error = str(exc)
    return render(
        request,
        "settings_web.html",
        {
            "user": user,
            "users": db.list_users(active_only=True),
            "credentials": db.list_web_credentials(),
            "role_label": role_label,
            "message": message,
            "error": error,
        },
        status_code=400 if error else 200,
    )


@router.get("/main-source")
async def main_source_settings(
    request: Request,
    user=Depends(require_catalog_admin),
    db: Database = Depends(get_db),
):
    return render(
        request,
        "settings_main_source.html",
        _main_source_context(db, user),
    )


def _edit_hit_context(hit: dict) -> dict:
    row = hit["row"]
    fields = main_source_svc.edit_fields(row)
    iid = main_source_svc._cell_str(row.get("id"))
    return {
        "id": iid,
        "id_label": iid or main_source_svc.NO_ID_FA,
        "row_pos": hit["pos"],
        "details": main_source_svc.format_row_fa(row).split("\n"),
        "fields": [
            {"key": k, "label": main_source_svc.FIELD_LABELS_FA.get(k, k),
             "hint": main_source_svc.FIELD_HINTS_FA.get(k, ""), "n": i,
             "current": main_source_svc.current_value_fa(row, k)}
            for i, k in enumerate(fields, 1)
        ],
        "total": len(fields),
    }


def _edit_record_context(db: Database, user: dict, item_id: str) -> tuple[dict | None, str | None]:
    """Backward-compatible exact id lookup (v1.7.0 callers)."""
    frame = main_source_svc.load_primary_frame(db, bale_user_id=user["bale_user_id"])
    if frame is None or frame.empty:
        return None, "منبع اصلی خالی است. ابتدا فایل را آپلود یا رکورد جدید اضافه کنید."
    found = main_source_svc.search_inventory(frame, item_id)
    if found["exact"]:
        return _edit_hit_context(found["exact"]), None
    if found["matches"]:
        return None, None
    return None, f"چیزی برای «{item_id}» پیدا نشد."


@router.get("/main-source/edit")
async def main_source_edit_pick(
    request: Request,
    id: str = "",
    q: str = "",
    pos: str = "",
    user=Depends(require_feature(perm.MAIN_SOURCE_EDIT)),
    db: Database = Depends(get_db),
):
    """Search by 4-digit code, id, or keyword — same rules as the bot."""
    query = str(q or id or "").strip()
    ctx = _main_source_context(db, user)
    ctx["edit_query"] = query
    frame = main_source_svc.load_primary_frame(db, bale_user_id=user["bale_user_id"])
    if pos.strip():
        try:
            position = int(pos)
        except ValueError:
            ctx["error"] = "شمارهٔ رکورد نامعتبر است."
            return render(request, "settings_main_source.html", ctx, status_code=400)
        _idx, row = main_source_svc.row_at(frame, position)
        if row is None:
            ctx["error"] = "این رکورد دیگر در منبع اصلی نیست."
            return render(request, "settings_main_source.html", ctx, status_code=400)
        ctx["edit_record"] = _edit_hit_context({"pos": position, "row": row})
        return render(request, "settings_main_source.html", ctx)
    if not query:
        return render(request, "settings_main_source.html", ctx)
    if frame is None or frame.empty:
        ctx["error"] = "منبع اصلی خالی است. ابتدا فایل را آپلود یا رکورد جدید اضافه کنید."
        return render(request, "settings_main_source.html", ctx, status_code=400)
    found = main_source_svc.search_inventory(frame, query)
    if found["exact"]:
        ctx["edit_record"] = _edit_hit_context(found["exact"])
        return render(request, "settings_main_source.html", ctx)
    if found["matches"]:
        ctx["edit_matches"] = [
            {"pos": hit["pos"], "label": main_source_svc.match_label(hit)} for hit in found["matches"]
        ]
        ctx["edit_more"] = found["more"]
        ctx["edit_total"] = found["total"]
        return render(request, "settings_main_source.html", ctx)
    ctx["error"] = f"چیزی برای «{query}» پیدا نشد."
    return render(request, "settings_main_source.html", ctx, status_code=400)


@router.post("/main-source/edit")
async def main_source_edit(
    request: Request,
    user=Depends(require_feature(perm.MAIN_SOURCE_EDIT)),
    db: Database = Depends(get_db),
):
    """Step 2: every field answered separately; an empty field keeps the previous value."""
    form = await request.form()
    lookup_id = str(form.get("lookup_id") or "").strip()
    row_pos = None
    if str(form.get("row_pos") or "").strip():
        try:
            row_pos = int(str(form.get("row_pos")))
        except ValueError:
            row_pos = None
    if row_pos is None and not lookup_id:
        lookup_id = str(form.get("id") or "").strip()
    error = None
    message = None
    try:
        if row_pos is None and not lookup_id:
            raise ValueError("رکورد را با کد، آیدی یا کلیدواژه پیدا کنید.")
        frame = main_source_svc.load_primary_frame(db, bale_user_id=user["bale_user_id"])
        current = None
        if row_pos is not None:
            _idx, current = main_source_svc.row_at(frame, row_pos)
        if current is None:
            _idx, current = main_source_svc.find_row_by_id(frame if frame is not None else None, lookup_id)
        if current is None:
            raise KeyError(f"ردیفی با شناسه «{lookup_id or 'بدون آیدی'}» یافت نشد.")
        fields = main_source_svc.edit_fields(current)
        answers = {key: str(form.get(key) or "") for key in fields if key in form}
        updates = main_source_svc.collect_edit_updates(current, answers)
        if not updates:
            raise ValueError("تغییری ثبت نشد؛ همهٔ فیلدها همان مقدار قبلی را دارند (خانهٔ خالی = مقدار قبلی).")
        if msa.needs_approval(user) and main_source_svc.is_surplus_change(updates, current):
            # v1.7.20: a record becomes کد 1800 only with owner/manager approval (same as bot)
            full = {**main_source_svc.record_from_row(current), **updates}
            full["id"] = updates.get("id") or lookup_id or main_source_svc._cell_str(current.get("id"))
            req_id = msa.submit(db, user, full, allow_update=True)
            log_activity(db, user, "main_source_request_submitted", item_id=full.get("id") or "")
            msa.bale_send([u["bale_user_id"] for u in msa.approvers(db)],
                          msa.request_text_fa(msa.get(db, req_id)), msa.inline_markup(req_id))
            return render(request, "settings_main_source.html", _main_source_context(
                db, user, message=f"📨 درخواست #{req_id} ثبت شد؛ پس از تأیید مدیر/مالک اعمال می‌شود."))
        result = main_source_svc.upsert_row(
            db, lookup_id or main_source_svc._cell_str(current.get("id")), updates,
            bale_user_id=user["bale_user_id"], row_pos=row_pos,
        )
        try:
            from services import source_completion as _sc

            _sc.mark_done(db, lookup_id, by=user)
            _sc.mark_done(db, str(result.get("id") or ""), by=user)
        except Exception:  # noqa: BLE001
            pass
        log_activity(
            db, user, "web_edit_main_source_record",
            item_id=str(result.get("id") or lookup_id),
            changes_fa=main_source_svc.changes_fa(result.get("changes") or []),
        )
        message = f"✅ رکورد «{result.get('id')}» به‌روز شد."
    except (KeyError, ValueError) as exc:
        error = str(exc)
    return render(
        request,
        "settings_main_source.html",
        _main_source_context(db, user, message=message, error=error),
        status_code=400 if error else 200,
    )


@router.post("/main-source/add")
async def main_source_add(
    request: Request,
    user=Depends(require_feature(perm.MAIN_SOURCE_EDIT)),
    db: Database = Depends(get_db),
):
    error = None
    message = None
    form = await request.form()
    try:
        record = {
            key: str(form.get(key) or "").strip()
            for key in main_source_svc.INVENTORY_COLUMNS
        }
        if not record.get("priority"):
            raise ValueError("اولویت الزامی است؛ مقدار اولویت را تعیین کنید.")
        overwrite = str(form.get("overwrite") or "").strip() in {"1", "on", "true", "yes"}
        if msa.needs_approval(user):
            if not overwrite:
                frame = main_source_svc.load_primary_frame(db, bale_user_id=user["bale_user_id"])
                if frame is not None and main_source_svc.find_row_by_id(frame, record.get("id"))[0] is not None:
                    raise ValueError(f"شناسه «{record.get('id')}» از قبل در منبع اصلی هست؛ برای درخواست جایگزینی تیک جایگزینی را بزنید.")
            req_id = msa.submit(db, user, record, allow_update=overwrite)
            log_activity(db, user, "main_source_request_submitted", item_id=record.get("id") or "")
            msa.bale_send([u["bale_user_id"] for u in msa.approvers(db)],
                          msa.request_text_fa(msa.get(db, req_id)), msa.inline_markup(req_id))
            message = f"📨 درخواست #{req_id} ثبت شد؛ پس از تأیید مدیر/مالک اعمال می‌شود."
            return render(request, "settings_main_source.html",
                          _main_source_context(db, user, message=message), status_code=200)
        result = main_source_svc.add_row(
            db,
            record,
            bale_user_id=user["bale_user_id"],
            allow_update=overwrite,
        )
        log_activity(
            db, user, "web_add_main_source_record", item_id=str(result.get("id") or ""),
            action_fa="به‌روزرسانی" if result.get("action") == "updated" else "رکورد جدید",
        )
        action = "به‌روز" if result.get("action") == "updated" else "اضافه"
        message = f"✅ رکورد {action} شد («{result.get('id')}»)."
    except (KeyError, ValueError) as exc:
        error = str(exc)
    return render(
        request,
        "settings_main_source.html",
        _main_source_context(db, user, message=message, error=error),
        status_code=400 if error else 200,
    )


@router.post("/main-source/requests/{req_id}/{action}")
async def main_source_request_decide(
    request: Request,
    req_id: int,
    action: str,
    user=Depends(require_feature(perm.MAIN_SOURCE_EDIT)),
    db: Database = Depends(get_db),
):
    if action == "approve":
        req, text = msa.approve(db, req_id, user)
    elif action == "reject":
        req, text = msa.reject(db, req_id, user)
    else:
        req, text = None, "عملیات نامعتبر."
    ok = req is not None and req.get("decided_by") == str(user["bale_user_id"]) and text.startswith(("✅", "❌", "اعمال"))
    if ok:
        log_activity(db, user, "main_source_request_" + ("approved" if req["status"] == "approved" else "rejected"),
                     item_id=str((req.get("record") or {}).get("id") or req.get("subject") or ""))
        msa.bale_send([req["requester_id"]],
                      f"درخواست #{req['id']} شما برای «{req.get('subject') or (req.get('record') or {}).get('id')}»: {text}")
    return render(request, "settings_main_source.html",
                  _main_source_context(db, user, message=text if ok else None, error=None if ok else text),
                  status_code=200 if ok else 400)


@router.post("/main-source/upload")
async def main_source_upload(
    request: Request,
    user=Depends(require_feature(perm.MAIN_SOURCE_EDIT)),
    db: Database = Depends(get_db),
    file: UploadFile = File(...),
    allow_rate_loss: str = Form(""),
):
    """«📦 جایگزینی کامل منبع اصلی» — same shared pipeline as the bot (services.file_upload)."""
    from web.routers.files import run_excel_upload

    out = await run_excel_upload(db, user, file, "product_inventory", origin="main_source",
                                 allow_rate_loss=bool(allow_rate_loss))
    if out.ok and (out.approval_requests or out.completion_alert):
        from services import file_upload as _fu

        _fu.notify_outcome(db, out, user)
    return render(
        request,
        "settings_main_source.html",
        _main_source_context(db, user, message=out.text if out.ok else None, error=None if out.ok else out.text),
        status_code=200 if out.ok else 400,
    )


@router.get("/main-source/download.xlsx")
async def main_source_download(
    user=Depends(require_feature(perm.FILE_INPUTS, perm.MAIN_SOURCE_EDIT)),
    db: Database = Depends(get_db),
):
    """«📄 دانلود اکسل منبع اصلی» — same export as the bot."""
    from fastapi.responses import FileResponse

    from analytics.frames import load_primary_inventory
    from config import REPORT_DIR
    from excel.simple_report import export_dataframe_xlsx
    from services.file_names import fa_stem, unique_dir

    frame = load_primary_inventory(db, user)
    out = unique_dir(REPORT_DIR, "main_source") / f"{fa_stem('منبع اصلی')}.xlsx"
    empty = frame is None or frame.empty
    export_dataframe_xlsx(
        frame if not empty else pd.DataFrame(),
        out,
        columns=list(main_source_svc.INVENTORY_COLUMNS),
        header_map=main_source_svc.FIELD_LABELS_FA,
        sheet_name="ریز اطلاعات",
        allow_empty=empty,
    )
    log_activity(db, user, "download_main_source")
    return FileResponse(out, filename=out.name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.get("/main-source/sibling-defaults")
async def main_source_sibling_defaults(
    code: str = "",
    item_id: str = "",
    user=Depends(require_feature(perm.MAIN_SOURCE_EDIT)),
    db: Database = Depends(get_db),
):
    """JSON for the add-record form: values shared by ALL rows of the 4-digit code (same rule as bot)."""
    from fastapi.responses import JSONResponse

    from excel.id_parse import contractor_or_company_for_id

    frame = main_source_svc.load_primary_frame(db, bale_user_id=user["bale_user_id"])
    prefill, differing = main_source_svc.sibling_defaults(frame, code)
    prefill = {k: (v.item() if hasattr(v, "item") else v) for k, v in prefill.items()}
    contractor = contractor_or_company_for_id(item_id) if item_id.strip() else ""
    return JSONResponse({
        "code": code, "known": code.strip() in db.active_category_code_set(),
        "prefill": prefill, "differing": differing,
        "differing_fa": [main_source_svc.FIELD_LABELS_FA.get(c, c) for c in differing],
        "contractor_or_company": contractor,
    })


@router.post("/main-source/categories/add")
async def main_source_category_add(
    request: Request,
    user=Depends(require_feature(perm.MAIN_SOURCE_EDIT)),
    db: Database = Depends(get_db),
):
    """«➕ افزودن کد دسته» (same db.add_category_code as bot)."""
    form = await request.form()
    try:
        row = db.add_category_code(str(form.get("code") or "").strip(),
                                   label=str(form.get("label") or "").strip() or None,
                                   created_by=user["bale_user_id"])
        log_activity(db, user, "add_category_code", code=row.get("code"))
        msg, err = f"✅ کد دسته «{row.get('code')}» ثبت شد.", None
    except (ValueError, KeyError) as exc:
        msg, err = None, str(exc)
    return render(request, "settings_main_source.html", _main_source_context(db, user, message=msg, error=err),
                  status_code=400 if err else 200)


# ---------------------------------------------------------------- یادآور گزارش‌های الزامی
def _reminder_context(
    db: Database,
    user: dict,
    *,
    message: str | None = None,
    error: str | None = None,
) -> dict:
    from config import ROLES
    from services import mandatory_reminders as rem

    cfg = rem.load_config(db)
    info = rem.status_lines(db, cfg)
    status = info["status"]
    state = info["state"]
    return {
        "user": user,
        "cfg": cfg,
        "roles": ROLES,
        "users": db.list_users(active_only=True),
        "recipients": info["recipients"],
        "status": status,
        "status_label": rem.status_label_fa(status, cfg),
        "rows": info["rows"],
        "next_send": info["next_send"],
        "preview": rem.build_reminder_text(status, reason="start"),
        "field_labels": rem.FIELD_LABELS_FA,
        "limits": rem.LIMITS,
        "last_result": state.get("last_result"),
        "force_pending": bool(db.get_setting(rem.FORCE_KEY)),
        "role_label": role_label,
        "message": message,
        "error": error,
    }


@router.get("/reminders")
async def reminders_page(
    request: Request,
    user=Depends(require_feature(perm.REMINDERS)),
    db: Database = Depends(get_db),
):
    return render(request, "settings_reminders.html", _reminder_context(db, user))


@router.post("/reminders")
async def reminders_save(
    request: Request,
    user=Depends(require_feature(perm.REMINDERS)),
    db: Database = Depends(get_db),
):
    from services import mandatory_reminders as rem

    form = await request.form()
    clean, errors = rem.validate_numbers({k: form.get(k) for k in rem.LIMITS if form.get(k) is not None})
    if errors:
        return render(
            request,
            "settings_reminders.html",
            _reminder_context(db, user, error="\n".join(errors)),
            status_code=400,
        )
    cfg = rem.load_config(db)
    cfg.update(clean)
    cfg["enabled"] = form.get("enabled") in {"1", "on", "true"}
    cfg["roles"] = [str(r) for r in form.getlist("roles")]
    cfg["user_ids"] = [str(u) for u in form.getlist("user_ids")]
    extra = str(form.get("extra_ids") or "").strip()
    if extra:
        import re as _re

        for tok in _re.findall(r"\d+", extra.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))):
            if tok not in cfg["user_ids"]:
                cfg["user_ids"].append(tok)
    rem.save_config(db, cfg, updated_by=user["bale_user_id"])
    log_activity(db, user, "settings_reminders")
    return render(request, "settings_reminders.html", _reminder_context(db, user, message="✅ تنظیمات هشدار ماهانه ذخیره شد."))


@router.post("/reminders/send-now")
async def reminders_send_now(
    request: Request,
    user=Depends(require_feature(perm.REMINDERS)),
    db: Database = Depends(get_db),
):
    from services import mandatory_reminders as rem

    cfg = rem.load_config(db)
    if not rem.resolve_recipients(db, cfg):
        return render(
            request,
            "settings_reminders.html",
            _reminder_context(db, user, error="هیچ کاربری با دسترسی «ورود فایل‌ها» (یا گیرندهٔ اضافه) وجود ندارد."),
            status_code=400,
        )
    rem.request_force_send(db, requested_by=user["bale_user_id"])
    log_activity(db, user, "reminder_send_now")
    return render(
        request,
        "settings_reminders.html",
        _reminder_context(db, user, message="📨 درخواست ارسال ثبت شد؛ ربات بله حداکثر تا حدود یک دقیقه دیگر هشدار را می‌فرستد."),
    )


# ---------------------------------------------------------------- 🔐 دسترسی نقش‌ها
def _perm_context(user: dict, role: str, *, message: str | None = None, error: str | None = None) -> dict:
    from config import ROLES

    if role not in perm.EDITABLE_ROLES:
        role = perm.EDITABLE_ROLES[0]
    return {
        "user": user,
        "roles": [(r, ROLES.get(r, r)) for r in perm.EDITABLE_ROLES],
        "role": role,
        "role_fa": ROLES.get(role, role),
        "rows": perm.matrix_rows(role),
        "matrix": perm.matrix_text_fa().split("\n"),
        "message": message,
        "error": error,
    }


@router.get("/permissions")
async def permissions_page(
    request: Request,
    role: str = "",
    user=Depends(require_feature(perm.ROLE_PERMISSIONS)),
):
    return render(request, "settings_permissions.html", _perm_context(user, role))


@router.post("/permissions")
async def permissions_save(
    request: Request,
    user=Depends(require_feature(perm.ROLE_PERMISSIONS)),
    db: Database = Depends(get_db),
):
    form = await request.form()
    role = str(form.get("role") or "")
    if role not in perm.EDITABLE_ROLES:
        return render(request, "settings_permissions.html", _perm_context(
            user, role, error="دسترسی‌های مالک قابل تغییر نیست." if role == "owner" else "نقش نامعتبر است."
        ), status_code=400)
    enabled = {str(v) for v in form.getlist("feature")}
    changed = 0
    current = perm.role_features(role)
    for f in perm.TOGGLABLE_FEATURES:
        want = f in enabled
        if want != (f in current):
            ok, msg = perm.set_permission(db, user, role, f, want)
            if not ok:
                return render(request, "settings_permissions.html", _perm_context(user, role, error=msg), status_code=400)
            changed += 1
    return render(request, "settings_permissions.html", _perm_context(
        user, role, message=f"ذخیره شد ({changed} تغییر) — فوراً در ربات و وب اعمال می‌شود."
    ))


@router.post("/permissions/reset")
async def permissions_reset(
    request: Request,
    role: str = Form(...),
    user=Depends(require_feature(perm.ROLE_PERMISSIONS)),
    db: Database = Depends(get_db),
):
    ok, msg = perm.reset_role(db, user, role)
    ctx = _perm_context(user, role, message=msg if ok else None, error=None if ok else msg)
    return render(request, "settings_permissions.html", ctx, status_code=200 if ok else 400)


# ---- 📥 ورود نرخ‌های مصرف (v1.2.0) — same services.rates_import as the bot ----
_RATES_PLAN = "rates_import_plan:"


def _rates_dir(user: dict) -> Path:
    from config import UPLOAD_DIR

    d = UPLOAD_DIR / str(user["bale_user_id"]) / "rates_import"
    d.mkdir(parents=True, exist_ok=True)
    return d


@router.post("/main-source/rates/review")
async def rates_import_review(
    request: Request,
    user=Depends(require_feature(perm.MAIN_SOURCE_EDIT)),
    db: Database = Depends(get_db),
    file: UploadFile = File(...),
):
    import json

    from services import rates_import as ri

    name = (file.filename or "").strip()
    if not name.lower().endswith(".xlsx"):
        return render(request, "settings_main_source.html",
                      _main_source_context(db, user, error="فقط فایل .xlsx پذیرفته می‌شود."), status_code=400)
    dest = _rates_dir(user) / "incoming.xlsx"
    with dest.open("wb") as fh:
        shutil.copyfileobj(file.file, fh)
    plan = ri.plan_from_file(db, user, dest)
    if not plan.ok:
        return render(request, "settings_main_source.html",
                      _main_source_context(db, user, error=ri.summary_fa(plan)), status_code=400)
    ri.review_xlsx(plan, _rates_dir(user) / "review.xlsx")
    db.set_setting(_RATES_PLAN + str(user["bale_user_id"]), json.dumps(plan.to_dict(), ensure_ascii=False))
    ctx = _main_source_context(db, user)
    ctx["rates_review"] = {"text": ri.summary_fa(plan), "can_apply": bool(plan.fills or plan.conflicts),
                           "conflicts": len(plan.conflicts)}
    return render(request, "settings_main_source.html", ctx)


@router.get("/main-source/rates/review.xlsx")
async def rates_import_review_file(user=Depends(require_feature(perm.MAIN_SOURCE_EDIT))):
    from fastapi.responses import FileResponse, RedirectResponse

    path = _rates_dir(user) / "review.xlsx"
    if not path.is_file():
        return RedirectResponse("/settings/main-source", status_code=303)
    return FileResponse(path, filename="بررسی ورود نرخ‌های مصرف.xlsx",
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.post("/main-source/rates/apply")
async def rates_import_apply(
    request: Request,
    user=Depends(require_feature(perm.MAIN_SOURCE_EDIT)),
    db: Database = Depends(get_db),
    mode: str = Form("keep"),
):
    import json

    from services import rates_import as ri

    key = _RATES_PLAN + str(user["bale_user_id"])
    raw = db.get_setting(key)
    db.clear_setting(key)
    if mode == "cancel":
        return render(request, "settings_main_source.html",
                      _main_source_context(db, user, message="ورود نرخ‌ها لغو شد؛ منبع اصلی تغییری نکرد."))
    if not raw:
        return render(request, "settings_main_source.html",
                      _main_source_context(db, user, error="بررسی منقضی شده؛ دوباره فایل را بفرستید."), status_code=400)
    plan = ri.Plan.from_dict(json.loads(raw))
    res = ri.apply_plan(db, user, plan, overwrite=(mode == "over"))
    if not res.get("ok"):
        return render(request, "settings_main_source.html",
                      _main_source_context(db, user, error="⛔ " + str(res.get("error"))), status_code=400)
    if res.get("request"):
        req = res["request"]
        msa.bale_send([u["bale_user_id"] for u in msa.approvers(db)], req["text"], msa.inline_markup(req["id"]))
        log_activity(db, user, "main_source_request_submitted", item_id=req.get("subject") or "")
        return render(request, "settings_main_source.html", _main_source_context(
            db, user, message=f"📨 درخواست #{req['id']} (ورود نرخ‌های مصرف) ثبت شد؛ پس از تأیید مدیر/مالک "
                              "در منبع اصلی اعمال می‌شود."))
    log_activity(db, user, "web_rates_import", filled=res["filled"], overwritten=res["overwritten"])
    msg = (f"✅ نرخ‌های مصرف ذخیره شد: {res['filled']} خانهٔ خالی پر شد"
           + (f"، {res['overwritten']} مغایرت جایگزین شد" if res["overwritten"] else "")
           + ". پشتیبان پایگاه‌داده پیش از ذخیره گرفته شد.")
    return render(request, "settings_main_source.html", _main_source_context(db, user, message=msg))


# ---------------------------------------------------------------- 👷 نماینده پیمانکار
def _contractor_rep_context(
    db: Database,
    user: dict,
    *,
    message: str | None = None,
    error: str | None = None,
) -> dict:
    from services import contractor_rep as cr

    cfg = cr.load_config(db)
    recips = cr.resolve_recipients(db, cfg)
    listed = {u["bale_user_id"] for u in recips}
    missing = [i for i in cfg["user_ids"] if i not in listed]
    return {
        "user": user,
        "cfg": cfg,
        "weekdays": list(enumerate(cr.WEEKDAY_FA)),
        "report_items": list(cr.REPORT_LABEL_FA.items()),
        "format_items": list(cr.FORMAT_LABEL_FA.items()),
        "recips": recips,
        "missing": missing,
        "summary": cr.status_text(db),
        "start_warn": cr.START_WARN_FA,
        "force_pending": bool(db.get_setting(cr.FORCE_KEY)),
        "message": message,
        "error": error,
    }


@router.get("/contractor-rep")
async def contractor_rep_page(
    request: Request,
    user=Depends(require_feature(perm.USERS)),
    db: Database = Depends(get_db),
):
    return render(request, "settings_contractor_rep.html", _contractor_rep_context(db, user))


@router.post("/contractor-rep")
async def contractor_rep_save(
    request: Request,
    user=Depends(require_feature(perm.USERS)),
    db: Database = Depends(get_db),
):
    from services import contractor_rep as cr

    form = await request.form()
    cfg = cr.load_config(db)
    cfg["enabled"] = form.get("enabled") in {"1", "on", "true"}
    days: list[int] = []
    for raw in form.getlist("weekdays"):
        try:
            d = int(str(raw).translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")))
        except (TypeError, ValueError):
            continue
        if 0 <= d <= 6 and d not in days:
            days.append(d)
    if not days:
        return render(
            request,
            "settings_contractor_rep.html",
            _contractor_rep_context(db, user, error="دست‌کم یک روز هفته را انتخاب کنید."),
            status_code=400,
        )
    cfg["weekdays"] = days
    clock = cr.parse_clock(f"{form.get('hour', cfg['hour'])}:{form.get('minute', cfg['minute'])}")
    if not clock:
        return render(
            request,
            "settings_contractor_rep.html",
            _contractor_rep_context(db, user, error="ساعت یا دقیقه نامعتبر است."),
            status_code=400,
        )
    cfg["hour"], cfg["minute"] = clock
    reports = [k for k in cr.REPORT_KEYS if k in set(form.getlist("reports"))]
    if not reports:
        return render(
            request,
            "settings_contractor_rep.html",
            _contractor_rep_context(db, user, error="دست‌کم یک نوع گزارش را تیک بزنید."),
            status_code=400,
        )
    cfg["reports"] = reports
    formats = [k for k in cr.FORMATS if k in set(form.getlist("formats"))]
    if not formats:
        return render(
            request,
            "settings_contractor_rep.html",
            _contractor_rep_context(db, user, error="دست‌کم یک قالب (PDF یا اکسل) را تیک بزنید."),
            status_code=400,
        )
    cfg["formats"] = formats
    cr.save_config(db, cfg, updated_by=user["bale_user_id"])
    log_activity(db, user, "settings_contractor_rep")
    return render(
        request,
        "settings_contractor_rep.html",
        _contractor_rep_context(db, user, message="✅ تنظیمات نماینده پیمانکار ذخیره شد."),
    )


@router.post("/contractor-rep/add")
async def contractor_rep_add(
    request: Request,
    user=Depends(require_feature(perm.USERS)),
    db: Database = Depends(get_db),
):
    from services import contractor_rep as cr

    form = await request.form()
    ok, msg, _url = cr.add_representative(db, user, form.get("user_id"))
    if ok:
        log_activity(db, user, "contractor_rep_add")
    return render(
        request,
        "settings_contractor_rep.html",
        _contractor_rep_context(db, user, message=msg if ok else None, error=None if ok else msg),
        status_code=200 if ok else 400,
    )


@router.post("/contractor-rep/remove")
async def contractor_rep_remove(
    request: Request,
    user=Depends(require_feature(perm.USERS)),
    db: Database = Depends(get_db),
):
    from services import contractor_rep as cr

    form = await request.form()
    ok, msg = cr.remove_representative(db, user, form.get("user_id"))
    if ok:
        log_activity(db, user, "contractor_rep_remove")
    return render(
        request,
        "settings_contractor_rep.html",
        _contractor_rep_context(db, user, message=msg if ok else None, error=None if ok else msg),
        status_code=200 if ok else 400,
    )


@router.post("/contractor-rep/send-now")
async def contractor_rep_send_now(
    request: Request,
    user=Depends(require_feature(perm.USERS)),
    db: Database = Depends(get_db),
):
    from services import contractor_rep as cr

    cfg = cr.load_config(db)
    if not cfg["user_ids"]:
        return render(
            request,
            "settings_contractor_rep.html",
            _contractor_rep_context(db, user, error="هیچ شناسه‌ای در فهرست نیست؛ ابتدا نماینده را اضافه کنید."),
            status_code=400,
        )
    cr.request_force_send(db, requested_by=user["bale_user_id"])
    log_activity(db, user, "contractor_rep_send_now")
    return render(
        request,
        "settings_contractor_rep.html",
        _contractor_rep_context(
            db,
            user,
            message="📨 درخواست ارسال ثبت شد؛ ربات بله حداکثر تا حدود یک دقیقه دیگر گزارش را می‌فرستد.\n"
            + cr.START_WARN_FA,
        ),
    )

