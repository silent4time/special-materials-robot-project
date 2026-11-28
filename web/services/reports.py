"""Build report PDFs + Excel for the web dashboard (reuses analytics + shared generators)."""
from __future__ import annotations

from services.units import fmt_num as _fmtn
from services import user_errors

from bot.activity import display_message as _act_disp
import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from services.unit_source import main_source_maps
from analytics.tundish import (
    rates_basis_suffix,
    critical_materials,
    daily_rates,
    surplus_materials,
)
from bot.jalali import format_datetime
from config import CRITICAL_DAYS, REPORT_DIR, SURPLUS_COVER_DAYS, ensure_dirs
from db.models import Database
from excel.simple_report import generate_simple_report_xlsx
from pdf.generator import generate_monthly_summary_pdf, generate_simple_report_pdf
from web.services.data import (
    frames_completeness,
    letterhead_path,
    load_frames,
    resolve_remaining,
    resolve_warehouse_remaining,
)

logger = logging.getLogger(__name__)


# Shared base material columns (services.material_columns): rows carry material_name only →
# matched to the main source by «آیدی - شرح» / exact name; one row per material (per ID).
from services.material_columns import SPEC_RATES as RATES_SPEC  # noqa: E402
from services.material_columns import SPEC_WAREHOUSE as WAREHOUSE_SPEC  # noqa: E402
from services.material_columns import remaining_spec  # noqa: E402


def _df_rows(df: pd.DataFrame | None, cols: list[str]) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []
    work = df.copy()
    for c in cols:
        if c not in work.columns:
            work[c] = None
    return work[cols].to_dict(orient="records")


_STEM_FA = {
    "remaining_critical": ("پوشش کوتاه‌مدت موجودی سایت", True),
    "surplus": ("گزارش مواد مازاد", True),
    "daily_rates": ("مصرف روزانه مواد", True),
    "user_activity": ("گزارش فعالیت کاربران", True),
    "critical_items": ("لیست اقلام بحرانی", False),  # the report appends its own date
}


def _stamp_stem(stem: str) -> str:
    """«<private folder>/<Persian name>» relative to REPORT_DIR (download name = Persian)."""
    from services.file_names import fa_stem, unique_dir

    ensure_dirs()
    label, dated = _STEM_FA.get(stem, (stem, True))
    folder = unique_dir(REPORT_DIR, f"web_{stem}")
    return f"{folder.name}/{fa_stem(label, dated=dated)}"


def generate_remaining_critical_pdf(
    db: Database, user: dict[str, Any], *, days: int = 30
) -> tuple[Path | None, str | None]:
    """Returns (pdf_path, error_fa). Also writes sibling .xlsx next to the PDF."""
    pdf, xlsx, err = generate_remaining_critical_files(db, user, days=days)
    _ = xlsx
    return pdf, err


def generate_remaining_critical_files(
    db: Database, user: dict[str, Any], *, days: int = 30
) -> tuple[Path | None, Path | None, str | None]:
    """Returns (pdf_path, xlsx_path, error_fa). Empty data → Persian error, no files."""
    frames = load_frames(db, user)
    end = date.today()
    start = end - timedelta(days=max(0, days - 1))
    rates = daily_rates(
        frames.get("tank_consumption"),
        frames.get("monthly_consumption"),
        start=start,
        end=end,
    )
    rem, rem_source = resolve_remaining(db, frames)
    if rem is None or rem.empty:
        return None, None, "داده‌ای برای موجودی یافت نشد. ابتدا موجودی سایت یا فایل انبار را ثبت کنید."
    crit = critical_materials(rates, rem, CRITICAL_DAYS)
    rem_cols = ["material_name", "remaining_qty", "unit", "location"]
    crit_cols = ["material_name", "remaining_qty", "avg_daily", "days_of_cover", "unit"]
    range_label = f"{days} روز اخیر"
    title = f"پوشش کوتاه‌مدت موجودی سایت — {range_label}"
    subtitle = (
        f"مبنا: روزهای پوشش = موجودی فعلی ÷ میانگین مصرف روزانهٔ {range_label}{rates_basis_suffix(rates, range_label)}؛ "
        f"اقلام با پوشش کمتر از {CRITICAL_DAYS} روز بحرانی‌اند | منبع موجودی: {rem_source}"
    )
    sections = [
        {
            "title": f"موجودی باقیمانده ({rem_source})",
            "columns": rem_cols,
            "rows": _df_rows(rem, rem_cols),
            "material": remaining_spec(rem_source),
            "empty_message": "موجودی خالی است.",
            "header_bg": "#2e7d32",
        },
        {
            "title": f"مواد بحرانی (پوشش < {CRITICAL_DAYS} روز)",
            "columns": crit_cols,
            "rows": _df_rows(crit, crit_cols),
            "material": remaining_spec(rem_source),
            "empty_message": "ماده بحرانی‌ای شناسایی نشد.",
            "header_bg": "#c62828",
        },
    ]
    stem = _stamp_stem("remaining_critical")
    pdf_path = REPORT_DIR / f"{stem}.pdf"
    xlsx_path = REPORT_DIR / f"{stem}.xlsx"
    generate_simple_report_pdf(
        title=title,
        subtitle=subtitle,
        sections=sections,
        output_path=pdf_path,
        filename_stem="remaining_critical",
        letterhead_path=letterhead_path(db),
    )
    generate_simple_report_xlsx(
        title=title,
        subtitle=subtitle,
        sections=sections,
        output_path=xlsx_path,
        filename_stem="remaining_critical",
    )
    return pdf_path, xlsx_path, None


def generate_surplus_pdf(
    db: Database, user: dict[str, Any], *, days: int = 30
) -> tuple[Path | None, str | None]:
    pdf, xlsx, err = generate_surplus_files(db, user, days=days)
    _ = xlsx
    return pdf, err


def generate_surplus_files(
    db: Database, user: dict[str, Any], *, days: int = 30
) -> tuple[Path | None, Path | None, str | None]:
    frames = load_frames(db, user)
    end = date.today()
    start = end - timedelta(days=max(0, days - 1))
    rates = daily_rates(
        frames.get("tank_consumption"),
        frames.get("monthly_consumption"),
        start=start,
        end=end,
    )
    rem, rem_source = resolve_warehouse_remaining(db, frames)
    if rem is None or rem.empty:
        return None, None, "داده‌ای برای محاسبه مازاد یافت نشد (منبع اصلی)."
    surplus = surplus_materials(rates, rem)
    if surplus is None or surplus.empty:
        return None, None, "ماده مازادی شناسایی نشد."
    cover_th = max(float(CRITICAL_DAYS) * 3.0, float(SURPLUS_COVER_DAYS))
    cols = [
        "material_name",
        "remaining_qty",
        "surplus_qty",
        "avg_daily",
        "days_of_cover",
        "forecast_need",
        "unit",
        "surplus_reason",
    ]
    range_label = f"{days} روز اخیر"
    title = f"گزارش مواد مازاد — {range_label}"
    subtitle = (
        f"منبع موجودی: {rem_source} | نرخ مصرف بر اساس {range_label}{rates_basis_suffix(rates, range_label)} | "
        f"تعریف: پوشش > {_fmtn(cover_th)} روز؛ "
        f"کد دسته ۱۸۰۰ به‌صورت خودکار اقلام مازاد محسوب می‌شود"
    )
    rows = _df_rows(surplus, cols)
    stem = _stamp_stem("surplus")
    pdf_path = REPORT_DIR / f"{stem}.pdf"
    xlsx_path = REPORT_DIR / f"{stem}.xlsx"
    generate_simple_report_pdf(
        title=title,
        subtitle=subtitle,
        columns=cols,
        rows=rows,
        material=WAREHOUSE_SPEC,
        empty_message="ماده مازادی شناسایی نشد.",
        output_path=pdf_path,
        filename_stem="surplus",
        letterhead_path=letterhead_path(db),
    )
    generate_simple_report_xlsx(
        title=title,
        subtitle=subtitle,
        columns=cols,
        rows=rows,
        material=WAREHOUSE_SPEC,
        empty_message="ماده مازادی شناسایی نشد.",
        output_path=xlsx_path,
        filename_stem="surplus",
    )
    return pdf_path, xlsx_path, None


def remaining_or_site(
    db: Database, frames: dict[str, Any]
) -> pd.DataFrame:
    """Backward-compat: site preferred (remaining/critical), else منبع اصلی."""
    rem, _ = resolve_remaining(db, frames)
    return rem


def generate_user_activity_pdf(
    db: Database, user: dict[str, Any], *, days: int = 30
) -> tuple[Path | None, str | None]:
    pdf, xlsx, err = generate_user_activity_files(db, user, days=days)
    _ = xlsx
    return pdf, err


def generate_user_activity_files(
    db: Database, user: dict[str, Any], *, days: int = 30
) -> tuple[Path | None, Path | None, str | None]:
    tehran = ZoneInfo("Asia/Tehran")
    end_g = date.today()
    start_g = end_g - timedelta(days=max(0, days - 1))
    start_local = datetime.combine(start_g, datetime.min.time(), tzinfo=tehran)
    end_local = datetime.combine(end_g, datetime.max.time().replace(microsecond=0), tzinfo=tehran)
    rows = db.list_user_activities(
        start_iso=start_local.astimezone(ZoneInfo("UTC")).isoformat(),
        end_iso=end_local.astimezone(ZoneInfo("UTC")).isoformat(),
        newest_first=True,
    )
    if not rows:
        return None, None, "در این بازه فعالیتی ثبت نشده است."
    pdf_rows = [
        {"زمان": format_datetime(r.get("created_at")), "فعالیت": _act_disp(r)}
        for r in rows
    ]
    range_label = f"{days} روز اخیر"
    title = f"گزارش فعالیت کاربران — {range_label}"
    subtitle = f"{len(pdf_rows)} فعالیت (جدیدترین ابتدا)"
    stem = _stamp_stem("user_activity")
    pdf_path = REPORT_DIR / f"{stem}.pdf"
    xlsx_path = REPORT_DIR / f"{stem}.xlsx"
    generate_simple_report_pdf(
        title=title,
        subtitle=subtitle,
        columns=["زمان", "فعالیت"],
        rows=pdf_rows,
        empty_message="در این بازه داده‌ای برای این گزارش نیست.",
        output_path=pdf_path,
        filename_stem="user_activity",
        letterhead_path=letterhead_path(db),
    )
    generate_simple_report_xlsx(
        title=title,
        subtitle=subtitle,
        columns=["زمان", "فعالیت"],
        rows=pdf_rows,
        empty_message="در این بازه داده‌ای برای این گزارش نیست.",
        output_path=xlsx_path,
        filename_stem="user_activity",
    )
    return pdf_path, xlsx_path, None


def generate_monthly_summary_web(
    db: Database, user: dict[str, Any]
) -> tuple[Path | None, str | None]:
    """Latest monthly extract → PDF summary; also writes sibling Excel when built."""
    pdf, xlsx, err = generate_monthly_summary_files(db, user)
    _ = xlsx
    return pdf, err


def generate_monthly_summary_files(
    db: Database, user: dict[str, Any], section: str | None = None
) -> tuple[Path | None, Path | None, str | None]:
    """Monthly summary → PDF + Excel (same as the bot).

    v1.7.20: ``section`` = billet / bloom / slab / all («مجموع بخش‌ها», default) → the
    per-section file(s) + the «مصرف» page (table + HEAT/TUNDISH chart).
    """
    from excel.monthly_summary import (
        build_monthly_summary,
        summary_sections_for_pdf,
    )
    from services import monthly_sections as msec

    choice = section if section in msec.CHOICE_ORDER else msec.ALL
    extract = db.get_latest_extracted_any("monthly_consumption")
    if not extract:
        extract = db.get_latest_extracted(user["bale_user_id"], "monthly_consumption")
    legacy = None
    for key in ("raw_path", "clean_path"):
        p = (extract or {}).get(key)
        if p and Path(str(p)).is_file():
            legacy = Path(str(p))
            break
    if legacy is None and not msec.has_any(db):
        if not extract:
            return None, None, "فایل مصرف ماهیانه مواد یافت نشد."
        return None, None, "مسیر فایل مصرف ماهیانه روی دیسک یافت نشد."
    plan = msec.resolve_report(db, choice, legacy_path=legacy, legacy_label="آخرین فایل مصرف ماهیانه")
    if plan["sources"] is None:
        return None, None, f"فایل مصرف ماهیانهٔ «{msec.SECTION_FA.get(choice, choice)}» یافت نشد."
    try:
        ensure_dirs()
        from services.file_names import fa_stem, unique_dir

        title = f"خلاصه مصرفی ماهیانه — {msec.SECTION_FA.get(choice, '')}"
        excel_path = unique_dir(REPORT_DIR, "web_monthly_summary") / f"{fa_stem(title)}.xlsx"
        from services.main_source import load_primary_frame, monthly_stats_exclude_ids

        dash = plan.get("dashboard")
        exclude_ids = monthly_stats_exclude_ids(load_primary_frame(db, bale_user_id=user["bale_user_id"]))
        data, excel_path = build_monthly_summary(
            plan["sources"], excel_out=excel_path, unit_maps=main_source_maps(db),
            group=plan.get("group"), dashboard=dash, exclude_ids=exclude_ids,
        )
        sections = summary_sections_for_pdf(data)
        path = Path(excel_path).with_suffix(".pdf")
        generate_monthly_summary_pdf(
            sections,
            grand_kg=data.grand_kg,
            output_path=path,
            title=title,
            letterhead_path=letterhead_path(db),
            dashboard=dash,
        )
        return path, Path(excel_path), None
    except ValueError as exc:
        return None, None, str(exc) or "در این بازه داده‌ای برای خلاصه مصرف نیست."
    except Exception as exc:  # noqa: BLE001
        logger.exception("monthly summary web failed")
        return None, None, user_errors.error_fa("خطا در تولید خلاصه", exc)


def data_status(db: Database, user: dict[str, Any]) -> dict[str, Any]:
    from web.services.data import data_completeness

    frames = load_frames(db, user)
    return {
        "completeness": data_completeness(db, user),
        "frames_completeness": frames_completeness(frames),
        "site_stock_date": db.get_latest_site_stock_date(),
    }


def generate_critical_items_files(
    db: Database,
    user: dict[str, Any],
    *,
    reno_mode: str = "with",
    report_date=None,
):
    """اقلام بحرانی (company PDF / contractor PDF / 2-sheet xlsx).

    ``reno_mode``: "with" «با نوسازی» | "without" «بدون نوسازی». Report date =
    today (no month selection); basis = 3 complete months before it.

    Thin wrapper over the shared ``services.critical_items_report`` (same code
    path as the bot). Returns a ``CriticalItemsResult``.
    """
    from services.critical_items_report import generate_critical_items_files as _gen

    try:
        return _gen(
            db,
            user,
            report_date=report_date,
            file_prefix=_stamp_stem("critical_items"),
            letterhead_path=letterhead_path(db),
            reno_mode=reno_mode,
        )
    except Exception as exc:  # noqa: BLE001
        from services.critical_items_report import CriticalItemsResult

        logger.exception("critical items web failed")
        return CriticalItemsResult(error=user_errors.error_fa("خطا در تولید گزارش اقلام بحرانی", exc))


def generate_daily_files(
    db: Database, user: dict[str, Any], *, days: int = 30, section: str = "",
    month: tuple[int, int] | None = None, basis_note: str = "",
) -> tuple[Path | None, Path | None, str | None]:
    """«📈 مصرف روزانه مواد» — same data/columns/basis as the bot (_run_daily_report)."""
    from services import comprehensive_report as comprehensive_svc

    frames = comprehensive_svc.section_frames(load_frames(db, user), section or None)
    if frames.get("tank_consumption") is None and frames.get("monthly_consumption") is None:
        return None, None, "داده‌ای نیست: ابتدا موجودی روزانه سایت یا فایل مصرف ماهیانه را ثبت کنید."
    if month:
        # one Jalali month (web «ماه جاری» / latest month with data) — same as the bot
        from bot.jalali import format_month_year_range, month_year_to_gregorian_bounds

        start, end = month_year_to_gregorian_bounds(tuple(month), tuple(month))
        range_label = format_month_year_range(tuple(month), tuple(month))
        if basis_note:
            range_label = f"{range_label} ({basis_note})"
    else:
        end = date.today()
        start = end - timedelta(days=max(0, days - 1))
        range_label = f"{days} روز اخیر"
    rates = daily_rates(frames.get("tank_consumption"), frames.get("monthly_consumption"), start=start, end=end)
    sec_label = comprehensive_svc.section_label(section or None)
    if rates is None or rates.empty:
        return None, None, f"در بازهٔ {range_label} داده‌ای برای این گزارش نیست."
    cols = ["material_name", "tundish_type", "tundish_id", "avg_daily", "total_qty", "days_span", "unit", "source"]
    title = f"مصرف روزانه مواد — {range_label} — {sec_label}"
    subtitle = (
        f"بخش: {sec_label} | مبنا: میانگین مصرف روزانه هر ماده/تاندیش = مصرف ثبت‌شده در {range_label} ÷ "
        f"روزهای ماه‌های دارای داده (ماه بدون داده حذف می‌شود، صفر حساب نمی‌شود){rates_basis_suffix(rates, range_label)}"
    )
    rows = _df_rows(rates, cols)
    stem = _stamp_stem("daily_rates")
    pdf_path = REPORT_DIR / f"{stem}.pdf"
    xlsx_path = REPORT_DIR / f"{stem}.xlsx"
    kw = dict(title=title, subtitle=subtitle, columns=cols, rows=rows, material=RATES_SPEC,
              empty_message="در این بازه داده‌ای برای این گزارش نیست.", filename_stem="daily_rates")
    generate_simple_report_pdf(output_path=pdf_path, letterhead_path=letterhead_path(db), **kw)
    generate_simple_report_xlsx(output_path=xlsx_path, **kw)
    return pdf_path, xlsx_path, None
