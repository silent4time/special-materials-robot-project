"""Shared Excel upload pipeline for «📥 به‌روزرسانی موجودی انبار», «📥 مصرف ماهیانه اقلام» and
the full منبع اصلی replacement — used by BOTH the Bale bot and the web panel (no duplicated
logic). Rules live in services.main_source (stock update = quantity only; a unique source
id absent from a valid snapshot is set to 0 and not deleted; known-code new ids with
sibling prefill, never 1800/unknown codes, rates-wipe refusal).
"""
from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from bot.activity import log_activity, resolve_display_name
from config import FILE_TYPES
from excel.processor import (
    ExcelValidationError,
    extract_and_save_clean,
    load_excel,
    looks_like_product_inventory,
    merge_clean_frames,
    write_clean_excel,
)
from services import inbound_report as inbound_svc
from services import main_source as main_source_svc
from services import permissions as perm
from services import user_errors

logger = logging.getLogger(__name__)

# Headline of a stock-only warehouse upload. It must not say the master file
# («منبع اصلی») was replaced; that wording stays on a real full-source upload.
DAILY_STOCK_OK_FA = "✅ موجودی روزانه به‌روزرسانی شد."


def _restore_previous_source(db: Any, user: dict, previous_clean: Path | None, latest_inv: dict | None) -> None:
    """Put the live منبع اصلی pointer back if a full replace or stock merge was refused."""
    if previous_clean is not None and latest_inv and latest_inv.get("clean_path"):
        orig = Path(str(latest_inv["clean_path"]))
        try:
            if Path(previous_clean).resolve() != orig.resolve() and Path(previous_clean).exists():
                shutil.copy2(previous_clean, orig)
            db.update_extracted_clean_path(int(latest_inv["id"]), str(orig))
        except Exception:  # noqa: BLE001
            logger.exception("could not restore منبع اصلی after refused upload")
    db.set_pending_file_type(user["bale_user_id"], None)


def extract_stamp() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")


@dataclass
class UploadOutcome:
    ok: bool
    kind: str
    pending: str
    text: str
    session: dict | None = None
    inbound_report: dict | None = None
    unit_alert: dict | None = None
    missing_alert: dict | None = None
    # v1.7.20: owner/manager approval requests created by this upload (not yet notified)
    approval_requests: list = None  # type: ignore[assignment]
    # v1.7.20: new ids auto-added by a stock upload → uploader + owner/manager message
    completion_alert: dict | None = None
    # v1.7.20: per-section monthly consumption registration result
    monthly_sections: dict | None = None
    # v1.7.23: rows kept in the clean file (batch summary of multi-file monthly uploads)
    kept_rows: int | None = None

    def __post_init__(self) -> None:
        if self.approval_requests is None:
            self.approval_requests = []


def process_upload(
    db: Any,
    user: dict,
    dest: Path,
    pending: str,
    *,
    session: dict,
    upload_origin: str | None,
    actor_fa: str,
    allow_rate_loss: bool = False,
) -> UploadOutcome:
    """``dest`` = raw .xlsx already saved under UPLOAD_DIR/<uid>/<session>/<pending>.xlsx.

    ``upload_origin == "main_source"`` + MAIN_SOURCE_EDIT = full منبع اصلی replacement,
    otherwise a product_inventory upload is a stock update.
    """
    dest = Path(dest)
    dest_dir = dest.parent
    # main-source units BEFORE this upload (a stock file must not compare with itself)
    try:
        from services.unit_source import main_source_maps

        unit_maps = main_source_maps(db)
    except Exception:  # noqa: BLE001
        unit_maps = ({}, {})
    # If a «مصرف ماهیانه / مواد مصرفی» upload actually matches the
    # منبع اصلی (product_inventory) cleaned format, treat it as a primary
    # inventory refresh so warehouse master data stays current.
    format_redirect_note = ""
    if pending == "monthly_consumption":
        try:
            peek = load_excel(dest, strict_tundish=False)
            if looks_like_product_inventory(peek):
                pending = "product_inventory"
                # Rename raw slot file to inventory name for clarity
                inv_dest = dest_dir / "product_inventory.xlsx"
                if dest.resolve() != inv_dest.resolve():
                    dest.replace(inv_dest)
                    dest = inv_dest
                format_redirect_note = (
                    "\n(فایل با قالب موجودی انبار شناسایی شد.)"
                )
                logger.info(
                    "monthly/consumables upload redirected to product_inventory for user %s",
                    user["bale_user_id"],
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("inventory-format peek failed: %s", exc)

    # v1.7.22: the Total (4-14) / mixed-section monthly file is no longer accepted — each
    # section's file is uploaded on its own and «مجموع بخش‌ها» is computed from them.
    if pending == "monthly_consumption":
        try:
            from services import monthly_sections as _msec_guard

            reject = _msec_guard.reject_reason_fa(dest)
        except Exception:  # noqa: BLE001
            reject = None
        if reject:
            dest.unlink(missing_ok=True)
            return UploadOutcome(ok=False, kind="monthly_total", pending=pending, text=reject)

    allowlist = None
    if pending == "product_inventory":
        allowlist = db.active_category_code_set()
        if (upload_origin == "main_source" and not format_redirect_note
                and perm.can(user, perm.MAIN_SOURCE_EDIT)):
            # v1.7.20: a full منبع اصلی file defines its own 4-digit codes; codes never
            # registered before are accepted (registered when the replacement is applied).
            known = main_source_svc.known_category_codes(db) or set()
            allowlist = set(allowlist or set()) | (main_source_svc.file_category_codes(dest) - known)
        if not allowlist:
            dest.unlink(missing_ok=True)
            return UploadOutcome(ok=False, kind="no_codes", pending=pending, text=(
                "لیست کدهای دسته‌بندی خالی است.\n"
                "ابتدا از «📤 ورود فایل‌ها» → «📦 منبع اصلی» → «➕ افزودن کد دسته» "
                "حداقل یک کد ۴ رقمی ثبت کنید، سپس دوباره فایل را بفرستید."))

    # Snapshot previous clean DF before extract overwrites the same clean_path.
    # For product_inventory also freeze the previous extract file so inbound
    # delta can compare against a readable pre-upload baseline later.
    slot_col = {
        "tank_consumption": "tank_path",
        "product_inventory": "inventory_path",
        "monthly_consumption": "monthly_path",
    }.get(pending)
    previous_clean = Path(session[slot_col]) if slot_col and session.get(slot_col) else None
    old_df = None
    prev_kept = 0
    if pending == "product_inventory":
        latest_inv = db.get_latest_extracted_any("product_inventory")
        if latest_inv and latest_inv.get("clean_path"):
            latest_path = Path(latest_inv["clean_path"])
            if latest_path.exists():
                try:
                    snap_dir = latest_path.parent / "snapshots"
                    snap_dir.mkdir(parents=True, exist_ok=True)
                    snap_path = snap_dir / f"product_inventory_{latest_inv['id']}.xlsx"
                    if not snap_path.exists():
                        shutil.copy2(latest_path, snap_path)
                    db.update_extracted_clean_path(
                        int(latest_inv["id"]), str(snap_path)
                    )
                    previous_clean = snap_path
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "could not preserve inventory snapshot: %s", exc
                    )
    if previous_clean is not None and previous_clean.exists():
        try:
            old_df = pd.read_excel(previous_clean, engine="openpyxl")
            prev_kept = int(len(old_df))
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not load previous clean for merge: %s", exc)
            old_df = None
            prev_kept = 0

    try:
        result = extract_and_save_clean(
            dest, pending, category_allowlist=allowlist
        )
    except ExcelValidationError as exc:
        dest.unlink(missing_ok=True)
        return UploadOutcome(ok=False, kind="extract", pending=pending, text=str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("extract failed")
        dest.unlink(missing_ok=True)
        return UploadOutcome(ok=False, kind="extract_error", pending=pending,
                             text=user_errors.error_fa("استخراج داده از فایل ناموفق بود", exc))

    new_kept = int(result.kept_row_count)
    merge_note = ""
    approval_reqs: list[dict] = []
    new_df_all = None
    stock_note = ""
    stock_info: dict = {}
    source_guard_error = ""
    skipped_note = ""
    rate_note = ""
    guard_kind = "guard"
    # t221u: «📥 موجودی انبار» (stock update) vs authorized full منبع اصلی upload.
    # Only stock updates feed the inbound report / move its baseline.
    full_source = (
        pending == "product_inventory"
        and upload_origin == "main_source"
        and not format_redirect_note
        and perm.can(user, perm.MAIN_SOURCE_EDIT)
    )
    is_stock_upload = pending == "product_inventory" and not full_source
    uploaded_stock_df: pd.DataFrame | None = None
    inbound_rejected: list[dict] = []
    if is_stock_upload:
        try:
            uploaded_stock_df = pd.read_excel(result.clean_path, engine="openpyxl")
        except Exception as exc:  # noqa: BLE001
            logger.warning("could not read uploaded stock frame for inbound: %s", exc)
    if full_source:
        try:
            new_df = pd.read_excel(result.clean_path, engine="openpyxl")
            from excel.id_parse import apply_id_segment_rule

            replaced, sibling_notes = main_source_svc.fill_new_ids_from_same_code(old_df, new_df)
            replaced, _old_mism = apply_id_segment_rule(replaced)
            if replaced is None or getattr(replaced, "empty", True):
                source_guard_error = "فایل جدید ردیفی ندارد؛ منبع اصلی تغییر نکرد."
                raise RuntimeError("empty full replace")
            from services import main_source_approvals as msa

            if msa.needs_approval(user):
                # v1.7.20: a non-owner/manager full replacement waits for approval; the live
                # منبع اصلی is restored untouched and the prepared file is staged.
                staged = main_source_svc.staging_dir() / f"full_{user['bale_user_id']}_{extract_stamp()}.xlsx"
                write_clean_excel(replaced, staged, pending)
                _restore_previous_source(db, user, previous_clean, latest_inv)
                req_id = msa.submit(db, user, {
                    "clean_path": str(staged), "raw_path": str(result.raw_path),
                    "rows": int(len(replaced)), "prev_rows": prev_kept,
                    "summary": main_source_svc.new_id_sibling_note_fa(sibling_notes).strip()[:1500],
                }, kind="full_replace")
                req = msa.get(db, req_id)
                return UploadOutcome(
                    ok=True, kind="approval", pending=pending, session=session,
                    approval_requests=[req] if req else [],
                    text=(f"📨 فایل کامل منبع اصلی ({len(replaced)} ردیف) آماده شد و درخواست #{req_id} "
                          "برای تأیید مالک/مدیر فرستاده شد. تا تأیید، منبع اصلی فعلی بدون تغییر می‌ماند.\n"
                          f"ثبت‌کننده: {actor_fa}"),
                )
            new_codes = main_source_svc.register_new_category_codes(db, replaced)
            write_clean_excel(replaced, result.clean_path, pending)
            result.kept_row_count = int(len(replaced))
            if new_codes:
                rate_note += f"\nکدهای دستهٔ تازهٔ فایل ثبت شد: {'، '.join(new_codes)}"
            merge_note = (
                f"\nجایگزینی بدون ادغام: فایل قبلی ({prev_kept} ردیف) کنار گذاشته شد. "
                f"نهایی {result.kept_row_count} ردیف."
                + main_source_svc.new_id_sibling_note_fa(sibling_notes)
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("full source replace failed: %s", exc)
            _restore_previous_source(db, user, previous_clean, latest_inv)
            return UploadOutcome(
                ok=False,
                kind="guard",
                pending=pending,
                text=(
                    source_guard_error
                    or user_errors.error_fa("جایگزینی منبع اصلی ناموفق بود؛ چیزی ذخیره نشد", exc)
                ),
            )
    elif old_df is not None and not old_df.empty:
        try:
            new_df = pd.read_excel(result.clean_path, engine="openpyxl")
            new_df_all = new_df
            if pending == "product_inventory":
                # منبع اصلی is the reference: a stock update never adds a new
                # 4-digit code nor a NEW 1800 row; an authorized full-source
                # upload may add both (shared rule in services.main_source).
                new_df, skipped = main_source_svc.filter_inventory_upload(
                    old_df, new_df, allow_new_codes=full_source
                )
                skipped_note = main_source_svc.skipped_rows_note_fa(skipped)
                if is_stock_upload:
                    inbound_rejected = list(skipped)
                    # v1.7.20: those rows (new کد 1800 / unknown code) go to owner/manager approval
                    pending_rows = main_source_svc.rows_for_approval(old_df, new_df_all, skipped)
                    if pending_rows:
                        from services import main_source_approvals as msa

                        rid = msa.submit(db, user, {
                            "rows": pending_rows,
                            "reason": "از فایل «به‌روزرسانی موجودی انبار»؛ ردیف جدید کد 1800 یا کد ۴ رقمی تازه "
                                      "فقط با تأیید مالک/مدیر به منبع اصلی اضافه می‌شود.",
                        }, kind="add_many")
                        req = msa.get(db, rid)
                        if req:
                            approval_reqs.append(req)
                            skipped_note += (f"\n📨 درخواست #{rid} برای افزودن این {len(pending_rows)} ردیف "
                                             "به مالک/مدیر فرستاده شد.")
                if skipped:
                    logger.info(
                        "inventory upload: %d rows skipped (full_source=%s)",
                        len(skipped), full_source,
                    )
            if is_stock_upload:
                merged, stock_info = main_source_svc.merge_stock_update(old_df, new_df)
                stock_note = main_source_svc.stock_update_note_fa(stock_info)
                fills = stock_info.get("proposed_fills") or []
                if fills:
                    from services import main_source_approvals as msa

                    rid = msa.submit(db, user, {"title": "پر کردن خانه‌های خالی از فایل موجودی انبار",
                                                "updates": fills}, kind="field_updates")
                    req = msa.get(db, rid)
                    if req:
                        approval_reqs.append(req)
                        stock_note += (f"\n📨 {len(fills)} خانهٔ خالی (شرح/کد/واحد) در فایل مقدار داشت؛ "
                                       f"فقط با تأیید مالک/مدیر پر می‌شود (درخواست #{rid}).")
            else:
                merged = merge_clean_frames(old_df, new_df, pending)
            if pending == "product_inventory":
                from excel.id_parse import apply_id_segment_rule

                if is_stock_upload:
                    # v1.7.20: stock upload = only «موجودی» of existing rows changes; the id
                    # rule (پیمانکار/شرکت) is applied to the NEW rows only.
                    merged = main_source_svc.apply_segment_rule_to_ids(
                        merged, [a["id"] for a in stock_info.get("added") or []])
                else:
                    merged, _old_mism = apply_id_segment_rule(merged)
                if main_source_svc.rates_wiped(old_df, merged):
                    source_guard_error = main_source_svc.RATES_WIPED_FA
                    raise RuntimeError("rates would be wiped")
                losses = main_source_svc.rate_losses(old_df, merged)
                if losses and not allow_rate_loss:
                    source_guard_error = main_source_svc.rate_loss_note_fa(losses)
                    guard_kind = "rate_loss"
                    raise RuntimeError("rates would be partially wiped")
                if losses:
                    rate_note += f"\n⚠️ {len(losses)} خانهٔ نرخ مصرف با تأیید شما خالی شد."
                if is_stock_upload and stock_info.get("added"):
                    rate_note += main_source_svc.added_without_rates_note_fa(
                        main_source_svc.added_without_rates(merged, stock_info["added"]))
            write_clean_excel(merged, result.clean_path, pending)
            result.kept_row_count = int(len(merged))
            merge_note = (
                f"\nهمسان‌سازی: قبلی {prev_kept} + جدید {new_kept} → نهایی {result.kept_row_count}."
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("merge clean frames failed: %s", exc)
            if pending == "product_inventory":
                _restore_previous_source(db, user, previous_clean, latest_inv)
                return UploadOutcome(ok=False, kind=guard_kind if source_guard_error else "guard",
                                     pending=pending, text=(
                    source_guard_error
                    or user_errors.error_fa("همسان‌سازی منبع اصلی ناموفق بود؛ چیزی ذخیره نشد", exc)))
            merge_note = "\n(" + user_errors.error_fa("همسان‌سازی انجام نشد", exc) + ")"

    # Session slots point at CLEAN file so analytics/PDF use filtered data
    session = db.store_file_slot(
        user["bale_user_id"], pending, str(result.clean_path)
    )
    extract_id = db.save_extracted(
        bale_user_id=user["bale_user_id"],
        session_id=session["id"],
        file_type=pending,
        raw_path=str(result.raw_path),
        clean_path=str(result.clean_path),
        row_count=result.kept_row_count,
        columns=result.columns,
    )

    catalog_note = ""
    monthly_sections = None
    completion_alert = None
    inbound_report = None
    inbound_note = ""
    if pending == "product_inventory":
        # automatic catalog sync after every منبع اصلی change (names updated too)
        from services.catalog_sync import note_fa as _cat_note, sync_after_change

        catalog_note = _cat_note(sync_after_change(db, result.clean_path))
        try:  # first upload included: warn when the saved منبع اصلی has no rates at all
            rate_note += main_source_svc.no_rates_warning_fa(pd.read_excel(result.clean_path, engine="openpyxl"))
        except Exception:  # noqa: BLE001
            logger.warning("no-rates check failed")
        catalog_note += rate_note
        if is_stock_upload and stock_info.get("added"):
            # v1.7.20 (item 4): new ids with a known code → pending-completion list +
            # message to the uploader AND owner/manager asking to complete the record.
            try:
                from services import source_completion as sc

                live_now = pd.read_excel(result.clean_path, engine="openpyxl")
                by_id = {main_source_svc._norm_id(r.get("id")): r for r in live_now.to_dict(orient="records")}
                added_full = []
                for a in stock_info["added"]:
                    row = dict(by_id.get(main_source_svc._norm_id(a["id"])) or {})
                    row.update({"id": a["id"], "category_code": a["category_code"],
                                "product_name": a.get("product_name") or row.get("product_name")})
                    row["prefilled"] = list(a.get("prefilled") or []) + ["contractor_or_company"]
                    # «اولویت» of a stock-added id is only the default → always asked
                    miss = sc.missing_fields(row)
                    row["missing"] = miss if "priority" in miss else [*miss, "priority"]
                    added_full.append(row)
                sc.register(db, added_full, origin="stock_upload", by=user)
                completion_alert = {"text": sc.notification_fa(added_full, actor=actor_fa), "items": added_full}
            except Exception:  # noqa: BLE001
                logger.exception("source completion registration failed")
        if is_stock_upload and uploaded_stock_df is not None:
            try:
                live_after = pd.read_excel(result.clean_path, engine="openpyxl")
                inbound_report = inbound_svc.record_stock_upload(
                    db,
                    uploaded=uploaded_stock_df,
                    live_before=old_df,
                    live_after=live_after,
                    rejected=inbound_rejected,
                    bale_user_id=user["bale_user_id"],
                    actor_display_name=resolve_display_name(user),
                    extract_id=extract_id,
                    raw_path=dest,
                )
                inbound_note = "\n\n" + inbound_svc.summary_text_fa(inbound_report)
            except Exception as exc:  # noqa: BLE001
                logger.exception("inbound report after stock upload failed")
                inbound_note = "\n(" + user_errors.error_fa("گزارش اقلام ورودی ساخته نشد", exc) + ")"
        elif full_source:
            inbound_note = (
                "\nآپلود کامل منبع اصلی — پایه «گزارش اقلام ورودی به انبار» تغییر نکرد."
            )
    elif pending == "monthly_consumption":
        # v1.7.20: «محل استفاده» from the monthly file is a منبع اصلی change other than
        # stock → never written directly; proposed to owner/manager for approval.
        try:
            monthly_clean = pd.read_excel(result.clean_path, engine="openpyxl")
            usage = main_source_svc.propose_usage_from_monthly(
                db, monthly_clean, bale_user_id=user["bale_user_id"])
            if usage.get("updates"):
                from services import main_source_approvals as msa

                title = "محل استفاده از فایل مصرف ماهیانه"
                msa.supersede_pending(db, kind="field_updates", title=title)
                rid = msa.submit(db, user, {"title": title, "updates": usage["updates"]}, kind="field_updates")
                req = msa.get(db, rid)
                if req:
                    approval_reqs.append(req)
                catalog_note += (
                    f"\n📨 محل استفادهٔ {len(usage['updates'])} قلم منبع اصلی از این فایل قابل تکمیل/اصلاح است؛ "
                    f"پس از تأیید مالک/مدیر اعمال می‌شود (درخواست #{rid})."
                )
            elif usage.get("reason") == "no_inventory":
                catalog_note += "\n(منبع اصلی برای پر کردن محل استفاده هنوز موجود نیست.)"
        except Exception as exc:  # noqa: BLE001
            logger.warning("usage_location proposal after monthly failed: %s", exc)
        try:
            from services import monthly_sections as msec

            monthly_sections = msec.register_upload(
                db, raw_path=Path(result.raw_path), clean_path=Path(result.clean_path),
                extract_id=extract_id, user=user)
            catalog_note += monthly_sections.get("note_fa") or ""
        except Exception as exc:  # noqa: BLE001
            logger.exception("monthly per-section registration failed")
            catalog_note += "\n(" + user_errors.error_fa("ثبت بخش فایل مصرف ماهیانه انجام نشد", exc) + ")"

    label = FILE_TYPES[pending]["label_fa"]
    if is_stock_upload:
        head = DAILY_STOCK_OK_FA
    else:
        head = f"✅ فایل «{label}» دریافت شد."
    reasons = result.drop_reasons or {}
    if pending == "product_inventory" and reasons:
        dropped_note = (
            f"\nحذف‌شده‌ها: دسته نامجاز={reasons.get('wrong_category', 0)}، "
            f"شناسه نامعتبر={reasons.get('bad_id', 0)}، "
            f"دسته خالی={reasons.get('bad_category', 0)}، "
            f"موجودی نامعتبر={reasons.get('bad_quantity', 0)}"
        )
    elif result.dropped_row_count > 0:
        dropped_note = f"\n({result.dropped_row_count} ردیف اضافی/نامعتبر حذف شد)"
    else:
        dropped_note = ""
    if pending == "product_inventory":
        from excel.id_parse import segment_mismatch_note_fa

        dropped_note += segment_mismatch_note_fa(result.segment_mismatches)
        dropped_note += skipped_note + stock_note
    extra_cols_note = ""
    if result.extra_columns_dropped:
        extra_cols_note = "\nستون‌های اضافی کنار گذاشته شد."
    actor_line = f"ثبت‌کننده: {actor_fa}"
    unit_alert = None
    if not (pending == "product_inventory" and upload_origin == "main_source"):
        try:
            from services.unit_mismatch import check_upload

            unit_alert = check_upload(
                db, raw_path=Path(result.raw_path), clean_path=Path(result.clean_path), file_type=pending,
                maps=unit_maps, file_label=label, actor=actor_fa,
            )
        except Exception:  # noqa: BLE001
            logger.exception("unit mismatch check failed")
    missing_alert = None
    if is_stock_upload and (stock_info or {}).get("missing"):
        try:
            from services.unit_mismatch import check_missing_stock

            missing_alert = check_missing_stock(db, raw_path=Path(result.raw_path), items=stock_info["missing"],
                                                file_label="به‌روزرسانی موجودی انبار", actor=actor_fa)
        except Exception:  # noqa: BLE001
            logger.exception("missing-stock alarm failed")
    if pending == "product_inventory":
        log_activity(db, user, "upload_product_inventory")
    elif pending == "monthly_consumption":
        log_activity(db, user, "upload_monthly_consumption")
    return UploadOutcome(
        ok=True, kind="ok", pending=pending, session=session, inbound_report=inbound_report,
        unit_alert=unit_alert, missing_alert=missing_alert,
        approval_requests=approval_reqs, completion_alert=completion_alert,
        monthly_sections=monthly_sections,
        kept_rows=int(new_kept),
        text=(
            f"{head}\n"
            f"از {result.raw_row_count} ردیف خام، {new_kept} ردیف نگه داشته شد."
            f"{merge_note}{dropped_note}{extra_cols_note}{catalog_note}{inbound_note}{format_redirect_note}\n"
            f"نسخه تمیز ذخیره و در پایگاه‌داده ثبت شد.\n"
            f"{actor_line}"
        ),
    )


def notify_outcome(db: Any, out: UploadOutcome, user: dict, send=None) -> dict:
    """Send what an upload produced to the people who must act (bot + web share this).

    * every approval request → each owner/manager with ✅/❌ buttons;
    * new-id completion message → uploader + every owner/manager.
    ``send(chat_id, text, markup)``; None → best-effort Bale send from the web process.
    """
    from services import main_source_approvals as msa

    sent = {"requests": 0, "completion": 0}
    approver_ids = [str(u["bale_user_id"]) for u in msa.approvers(db)]

    def _send(cid: str, text: str, markup: dict | None = None) -> bool:
        try:
            if send is not None:
                send(cid, text, markup)
                return True
            return bool(msa.bale_send([cid], text, markup))
        except Exception:  # noqa: BLE001
            logger.warning("upload notify failed")
            return False

    for req in out.approval_requests or []:
        for cid in approver_ids:
            sent["requests"] += int(_send(cid, req.get("text") or msa.request_text_fa(req), msa.inline_markup(req["id"])))
    if out.completion_alert and out.completion_alert.get("text"):
        # the uploader already got the same list in the upload reply (stock_update_note_fa)
        ids = [c for c in approver_ids if c != str(user["bale_user_id"])]
        for cid in ids:
            sent["completion"] += int(_send(cid, out.completion_alert["text"]))
    return sent
