"""Persist normalized main-goal inputs (text production stats / tundish Excel) and
build MonthRecord history + range reports from DB.

Shared by bot + web. Legacy ``main_goal_months.stats_json`` is kept in sync when
a month has production + all three section consumptions.
"""
from __future__ import annotations

from services.units import fmt_num as _fmtn
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from bot.jalali import format_date, format_month_year, jalali_today, tehran_now
from config import UPLOAD_DIR
from services import main_goal_history as mgh
from services import main_goal_report as mg

HISTORY_DIR_NAME = mgh.HISTORY_DIR_NAME
SECTIONS = mgh.SECTIONS

# Production-row source status (main_goal_production.source_status)
STATUS_VALID = "valid"
STATUS_CASTING_UNVALIDATED = "casting_needs_validation"
STATUS_FURNACE_PROVISIONAL = "furnace_tab_provisional"
NEEDS_CASTING_NOTE_FA = "نیاز به فایل‌های مصرف ماهیانهٔ بخش‌ها (PRODUCT)"
PROVISIONAL_LABEL_FA = "⚠ موقت (تب کوره) — " + NEEDS_CASTING_NOTE_FA


def is_provisional_production(row: dict | None) -> bool:
    """Furnace-tab production rows are provisional: kept for audit, excluded from calcs."""
    if not row:
        return False
    return (row.get("source_status") == STATUS_FURNACE_PROVISIONAL) or (
        (row.get("report_tab") or "") == "furnace"
    )


def usable_production(db: Any, period_key: str) -> dict | None:
    """Production row usable for section tonnage (None when absent or provisional)."""
    row = db.get_main_goal_production_by_key(period_key)
    return None if is_provisional_production(row) else row


def period_sort_key(year: int | None, month: int | None, period_key: str) -> str:
    if year and month:
        return f"{int(year):04d}-{int(month):02d}"
    return "9999-" + mg.normalize_text(period_key)


def _safe_dir(period_key: str) -> str:
    return re.sub(r"[^0-9A-Za-z_\-]+", "_", period_key).strip("_") or "period"


# ---------------------------------------------------------------- store production
@dataclass
class InputStoreOutcome:
    ok: bool
    error_fa: str | None = None
    period_key: str | None = None
    period_label: str = ""
    replaced: bool = False
    summary: str = ""
    ocr_result: Any = None  # legacy field (photo/OCR input removed)
    needs_confirm: bool = False
    tab_rejected: bool = False
    missing_parts: list[str] = field(default_factory=list)


def store_production_from_excel(
    db: Any,
    path: Path | str,
    *,
    user: dict,
    source: str,
    filename: str | None = None,
    period: mg.PeriodKey | None = None,
) -> InputStoreOutcome:
    path = Path(path)
    period = period or mg.detect_period(path, filename=filename)[0]
    if not period or period.kind != "month" or not period.year or not period.month:
        return InputStoreOutcome(
            ok=False,
            error_fa="ماه جلالی از فایل آمار تولید Excel تشخیص داده نشد.",
        )
    stats = mg.parse_production(path, period=period)
    if stats.total_tons <= 0:
        return InputStoreOutcome(
            ok=False,
            error_fa="تناژ از فایل Excel استخراج نشد: " + "؛ ".join(stats.missing or ["بدون مقدار"]),
        )
    from types import SimpleNamespace

    fake = SimpleNamespace(
        year=period.year,
        month=period.month,
        period_key=period.key(),
        period_label=period.label_fa(),
        slab_tons=stats.slab_tons,
        bloom_tons=stats.bloom_tons,
        billet_tons=stats.billet_tons,
        total_tons=stats.total_tons,
        notes=list(stats.notes),
        missing=list(stats.missing),
    )
    dest_dir = UPLOAD_DIR / HISTORY_DIR_NAME / _safe_dir(fake.period_key)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "production.xlsx"
    try:
        if path.resolve() != dest.resolve():
            shutil.copy2(path, dest)
    except OSError:
        dest = path
    now = tehran_now()
    row, replaced = db.upsert_main_goal_production(
        period_key=fake.period_key,
        period_label=fake.period_label,
        year=fake.year,
        month=fake.month,
        sort_key=period_sort_key(fake.year, fake.month, fake.period_key),
        slab_tons=fake.slab_tons,
        bloom_tons=fake.bloom_tons,
        billet_tons=fake.billet_tons,
        total_tons=fake.total_tons,
        melt_count=None,
        melt_weight_kg=None,
        product_weight_kg=None,
        slab_count=None,
        bloom_billet_count=None,
        melts_per_day=None,
        report_tab="excel",
        source_status=STATUS_VALID,
        slab_melt_count=None,
        bloom_melt_count=None,
        billet_melt_count=None,
        ccm1_tons=None,
        ccm2_tons=None,
        ccm3_tons=None,
        ccm4_tons=None,
        ccm5_tons=None,
        source_type="excel",
        source_path=str(dest),
        source_filename=filename or path.name,
        ocr_raw_text=None,
        ocr_confidence=None,
        ocr_fields_json=json.dumps({"source": "excel"}),
        manual_corrected=0,
        notes_json=json.dumps(fake.notes, ensure_ascii=False),
        missing_json=json.dumps(fake.missing, ensure_ascii=False),
        bale_user_id=user["bale_user_id"],
        actor_display_name=user.get("display_name"),
        source=source,
        created_at_tehran=now.isoformat(),
        jalali_date=format_date(now),
    )
    sync_month_aggregate(db, fake.period_key, user=user, source=source)
    verb = "جایگزین شد" if replaced else "ذخیره شد"
    return InputStoreOutcome(
        ok=True,
        period_key=fake.period_key,
        period_label=fake.period_label,
        replaced=replaced,
        summary=(
            f"✅ آمار تولید «{fake.period_label}» {verb} (از Excel).\n"
            f"تناژ: اسلب {fake.slab_tons:,.0f} | بلوم {fake.bloom_tons:,.0f} | "
            f"بیلت {fake.billet_tons:,.0f}"
        ),
        missing_parts=_missing_parts(db, fake.period_key),
    )


# ---------------------------------------------------------------- store tundish excel
def store_consumption_from_excel(
    db: Any,
    path: Path | str,
    section: str,
    *,
    user: dict,
    source: str,
    filename: str | None = None,
    period: mg.PeriodKey | None = None,
    inventory: pd.DataFrame | None = None,
) -> InputStoreOutcome:
    if section not in SECTIONS:
        return InputStoreOutcome(ok=False, error_fa=f"بخش نامعتبر: {section}")
    path = Path(path)
    period = period or mg.detect_period(path, filename=filename)[0]
    if not period or not period.year or not period.month:
        return InputStoreOutcome(
            ok=False,
            error_fa=f"ماه از فایل مصرف تاندیش {mg.SECTION_LABEL_FA[section]} تشخیص داده نشد.",
        )
    stats = mg.parse_consumption(path, section, period=period)
    # optional: patch+renovate as tundish if explicit tundish missing
    # (user said monthly tundish usage = patching + renovation summed)
    if stats.tundish_count is None:
        patch = renovate = None
        for line in stats.materials:
            fk = mg.fold_key(line.name)
            if "patch" in fk or "پچ" in line.name or "پatch" in fk:
                patch = (patch or 0) + line.quantity
            if "renov" in fk or "relin" in fk or "نوسازی" in line.name or "تعمیر" in line.name:
                renovate = (renovate or 0) + line.quantity
        # Also scan notes / raw labels via parse — materials skip those rows;
        # re-read for NO. PATCH / NO. RELIN style meta rows is already in parse_consumption
        # as tundish if labeled. Keep patch/renovate fields for audit.
    else:
        patch = renovate = None

    dest_dir = UPLOAD_DIR / HISTORY_DIR_NAME / _safe_dir(period.key())
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{section}_consumption.xlsx"
    try:
        if path.resolve() != dest.resolve():
            shutil.copy2(path, dest)
    except OSError:
        dest = path

    # Try extract patch/renovate counts from sheet labels
    patch_count, renovate_count = _extract_patch_renovate(path)
    if stats.tundish_count is None and (patch_count or renovate_count):
        stats.tundish_count = float(patch_count or 0) + float(renovate_count or 0)
        stats.notes.append(
            f"تعداد تاندیش = پچ({_fmtn(patch_count or 0)}) + نوسازی({_fmtn(renovate_count or 0)})"
        )

    mats = []
    for i, m in enumerate(stats.materials):
        mats.append(
            {
                "name": m.name,
                "quantity": m.quantity,
                "unit": m.unit,
                "item_id": m.item_id,
                "keyword": m.keyword,
                "sort_order": i,
            }
        )
    now = tehran_now()
    _row, replaced = db.upsert_main_goal_consumption(
        period_key=period.key(),
        period_label=period.label_fa(),
        year=period.year,
        month=period.month,
        sort_key=period_sort_key(period.year, period.month, period.key()),
        section=section,
        tundish_count=stats.tundish_count,
        melt_count=stats.melt_count,
        patch_count=patch_count,
        renovate_count=renovate_count,
        source_path=str(dest),
        source_filename=filename or path.name,
        notes_json=json.dumps(stats.notes, ensure_ascii=False),
        missing_json=json.dumps(stats.missing, ensure_ascii=False),
        bale_user_id=user["bale_user_id"],
        actor_display_name=user.get("display_name"),
        source=source,
        created_at_tehran=now.isoformat(),
        jalali_date=format_date(now),
        materials=mats,
    )
    sync_month_aggregate(db, period.key(), user=user, source=source, inventory=inventory)
    tc = f"{_fmtn(stats.tundish_count)}" if stats.tundish_count is not None else "—"
    verb = "جایگزین شد" if replaced else "ذخیره شد"
    return InputStoreOutcome(
        ok=True,
        period_key=period.key(),
        period_label=period.label_fa(),
        replaced=replaced,
        summary=(
            f"✅ مصرف تاندیش {mg.SECTION_LABEL_FA[section]} «{period.label_fa()}» {verb}.\n"
            f"تاندیش: {tc} | اقلام مواد: {len(mats)}"
        ),
        missing_parts=_missing_parts(db, period.key()),
    )


def _extract_patch_renovate(path: Path) -> tuple[float | None, float | None]:
    patch = renovate = None
    try:
        sheets = mg._read_all_sheets(path)  # noqa: SLF001 — shared parser helpers
    except Exception:  # noqa: BLE001
        return None, None
    for _name, df in sheets:
        for r in range(len(df)):
            label = mg.normalize_text(mg._row_label(df, r))  # noqa: SLF001
            if not label:
                continue
            f = mg.fold_key(label)
            val = None
            for c in range(min(df.shape[1], 6)):
                v = mg._to_float(df.iat[r, c])  # noqa: SLF001
                if v is not None and c > 0:
                    val = v
                    break
            if val is None:
                continue
            if "patch" in f or "پچ" in label or "لکه" in label:
                patch = (patch or 0) + float(val)
            if "renov" in f or "relin" in f or "نوسازی" in label or "رلاين" in label or "رلاین" in label:
                renovate = (renovate or 0) + float(val)
    return patch, renovate


# ---------------------------------------------------------------- completeness + sync
def _missing_parts(db: Any, period_key: str) -> list[str]:
    missing = []
    prod = db.get_main_goal_production_by_key(period_key)
    if not prod or is_provisional_production(prod):
        # v1.7.22: production comes from the three per-section monthly files (PRODUCT row);
        # name exactly which of them are still missing.
        from services import monthly_sections as msec

        ym = db._ym_of_key(period_key)
        secs = [s for s in msec.SECTIONS if not (ym and msec.has_month(db, s, ym[0], ym[1]))]
        if ym and secs:
            for s in secs:
                missing.append(f"مصرف ماهیانه {mg.SECTION_LABEL_FA[s]}")
        else:
            missing.append("آمار تولید" if not prod else f"آمار تولید ({NEEDS_CASTING_NOTE_FA})")
    have = {c["section"] for c in db.list_main_goal_consumption(period_key=period_key)}
    for sec in SECTIONS:
        if sec not in have and not section_not_produced(prod, sec):
            missing.append(f"مصرف تاندیش {mg.SECTION_LABEL_FA[sec]}")
    return missing


def _tonnage_source_note(prod: dict | None) -> str:
    """v1.7.20: which sections' tonnage came from the per-section monthly files."""
    if not prod or prod.get("tonnage_source") != "monthly_sections":
        return ""
    from services import monthly_sections as msec

    secs = prod.get("tonnage_sections") or []
    if len(secs) == len(msec.SECTIONS):
        return msec.TONNAGE_NOTE_FA
    return msec.TONNAGE_NOTE_FA + " — فقط " + "، ".join(msec.SECTION_FA[s] for s in secs) + " (بقیه از آمار تولید)"


def provisional_text_fa(tons: float | None) -> str:
    """One wording everywhere (bot + web) for a furnace-tab-only month."""
    t = f"{float(tons):,.0f} تن" if tons else "—"
    return f"موقت از تب کوره: {t} — تناژ ریخته‌گری ثبت نشده (فقط مرجع؛ در محاسبه استفاده نمی‌شود)"


def provisional_tons_by_key(db: Any) -> dict[str, float]:
    return {
        r["period_key"]: float(r.get("provisional_total_tons") or 0)
        for r in month_completeness(db) if r.get("production_provisional")
    }


def section_not_produced(prod: dict | None, section: str) -> bool:
    """True when the confirmed casting-tab production says the section cast 0 t that
    month — then no tundish file exists/is needed for it (e.g. مرداد 1405 بلوم)."""
    if not prod or is_provisional_production(prod):
        return False
    total = float(prod.get("total_tons") or 0)
    tons = prod.get(f"{section}_tons")
    try:
        return total > 0 and tons is not None and float(tons) == 0.0
    except (TypeError, ValueError):
        return False


def complete_period_keys(db: Any) -> set[str]:
    """Months whose required inputs are all present — the ONE source used by the
    main-goal status table and the mandatory-reminder screens (bot + web)."""
    return {r["period_key"] for r in month_completeness(db) if r["complete"]}


def month_completeness(db: Any) -> list[dict[str, Any]]:
    """Overview of every known period and which inputs are present."""
    keys = set(db.list_main_goal_period_keys_union())
    # also include keys only in legacy months
    out = []
    for key in sorted(keys):
        prod = db.get_main_goal_production_by_key(key)
        cons = {c["section"]: c for c in db.list_main_goal_consumption(period_key=key)}
        label = (
            (prod or {}).get("period_label")
            or next((c["period_label"] for c in cons.values()), None)
            or key
        )
        year = (prod or {}).get("year") or next((c.get("year") for c in cons.values()), None)
        month = (prod or {}).get("month") or next((c.get("month") for c in cons.values()), None)
        missing = _missing_parts(db, key)
        out.append(
            {
                "period_key": key,
                "label": label,
                "year": year,
                "month": month,
                "has_production": bool(prod) and not is_provisional_production(prod),
                "production_provisional": is_provisional_production(prod),
                "production_status": (prod or {}).get("source_status") or "",
                "production_note": (
                    PROVISIONAL_LABEL_FA if is_provisional_production(prod)
                    else ("⚠ پارسر ریخته‌گری اعتبارسنجی نشده"
                          if (prod or {}).get("source_status") == STATUS_CASTING_UNVALIDATED
                          else _tonnage_source_note(prod))
                ),
                "provisional_total_tons": (
                    float((prod or {}).get("total_tons") or 0) if is_provisional_production(prod) else None
                ),
                "sections": {s: s in cons for s in SECTIONS},
                "not_produced": [s for s in SECTIONS if s not in cons and section_not_produced(prod, s)],
                "missing": missing,
                "complete": not missing,
            }
        )
    out.sort(key=lambda r: period_sort_key(r["year"], r["month"], r["period_key"]))
    return out


def sync_month_aggregate(
    db: Any,
    period_key: str,
    *,
    user: dict,
    source: str,
    inventory: pd.DataFrame | None = None,
) -> dict | None:
    """When production + 3 consumptions exist, refresh legacy main_goal_months row."""
    prod = usable_production(db, period_key)
    cons_rows = {c["section"]: c for c in db.list_main_goal_consumption(period_key=period_key)}
    if not prod or any(s not in cons_rows for s in SECTIONS):
        return None
    production = mg.ProductionStats(
        slab_tons=float(prod.get("slab_tons") or 0),
        bloom_tons=float(prod.get("bloom_tons") or 0),
        billet_tons=float(prod.get("billet_tons") or 0),
        notes=json.loads(prod.get("notes_json") or "[]"),
        missing=json.loads(prod.get("missing_json") or "[]"),
    )
    consumptions: dict[str, mg.ConsumptionStats] = {}
    for sec in SECTIONS:
        c = cons_rows[sec]
        mats = [
            mg.MaterialLine(
                name=str(m.get("name") or ""),
                quantity=float(m.get("quantity") or 0),
                unit=str(m.get("unit") or "kg"),
                item_id=m.get("item_id"),
                keyword=m.get("keyword"),
            )
            for m in (c.get("materials") or [])
        ]
        consumptions[sec] = mg.ConsumptionStats(
            section=sec,
            tundish_count=c.get("tundish_count"),
            melt_count=c.get("melt_count"),
            materials=mats,
            notes=json.loads(c.get("notes_json") or "[]"),
            missing=json.loads(c.get("missing_json") or "[]"),
        )
    rate_rows = mg.build_rate_rows(production, consumptions, inventory=inventory)

    files_meta = {
        "production": {
            "path": prod.get("source_path"),
            "filename": prod.get("source_filename"),
            "source_type": prod.get("source_type"),
        }
    }
    for sec in SECTIONS:
        c = cons_rows[sec]
        files_meta[f"{sec}_consumption"] = {
            "path": c.get("source_path"),
            "filename": c.get("source_filename"),
        }
    result = mg.MainGoalResult(
        ok=True,
        error_fa=None,
        period=mg.PeriodKey(
            kind="month",
            year=prod.get("year"),
            month=prod.get("month"),
            raw=prod.get("period_label") or "",
        ),
        period_sources={},
        production=production,
        consumptions=consumptions,
        rate_rows=rate_rows or [],
        sections=[],
        target_tons=None,
        warnings=[],
    )
    now = tehran_now()
    row, _ = db.upsert_main_goal_month(
        period_key=period_key,
        period_label=prod.get("period_label") or period_key,
        period_kind="month",
        year=prod.get("year"),
        month=prod.get("month"),
        sort_key=period_sort_key(prod.get("year"), prod.get("month"), period_key),
        files_json=json.dumps(files_meta, ensure_ascii=False),
        stats_json=mgh._stats_json(result),  # noqa: SLF001
        summary_text=result.summary_text() if hasattr(result, "summary_text") else "",
        source=source,
        bale_user_id=user["bale_user_id"],
        actor_display_name=user.get("display_name"),
        created_at_tehran=now.isoformat(),
        jalali_date=format_date(now),
    )
    return row


# ---------------------------------------------------------------- load history from normalized DB
def _production_from_row(row: dict) -> mg.ProductionStats:
    return mg.ProductionStats(
        slab_tons=float(row.get("slab_tons") or 0),
        bloom_tons=float(row.get("bloom_tons") or 0),
        billet_tons=float(row.get("billet_tons") or 0),
        notes=json.loads(row.get("notes_json") or "[]"),
        missing=json.loads(row.get("missing_json") or "[]"),
    )


def _consumption_from_row(row: dict) -> mg.ConsumptionStats:
    mats = []
    for m in row.get("materials") or []:
        mats.append(
            mg.MaterialLine(
                name=str(m.get("name") or ""),
                quantity=float(m.get("quantity") or 0),
                unit=str(m.get("unit") or "kg"),
                item_id=m.get("item_id"),
                keyword=m.get("keyword"),
            )
        )
    return mg.ConsumptionStats(
        section=str(row["section"]),
        tundish_count=row.get("tundish_count"),
        melt_count=row.get("melt_count"),
        materials=mats,
        notes=json.loads(row.get("notes_json") or "[]"),
        missing=json.loads(row.get("missing_json") or "[]"),
    )


def load_history_from_db(db: Any, *, include_incomplete: bool = True) -> list[mgh.MonthRecord]:
    """Build MonthRecords from normalized tables; fall back to legacy months."""
    by_key: dict[str, mgh.MonthRecord] = {}
    # legacy first (may be overwritten by normalized)
    for row in db.list_main_goal_months():
        try:
            by_key[str(row["period_key"])] = mgh.month_record_from_row(row)
        except Exception:  # noqa: BLE001
            continue
    # overlay / add from normalized production + consumption
    prods = {p["period_key"]: p for p in db.list_main_goal_production()}
    all_cons = db.list_main_goal_consumption()
    cons_by_key: dict[str, dict[str, dict]] = {}
    for c in all_cons:
        cons_by_key.setdefault(c["period_key"], {})[c["section"]] = c

    keys = set(prods) | set(cons_by_key) | set(by_key)
    out: list[mgh.MonthRecord] = []
    for key in keys:
        prod = prods.get(key)
        cons_map = cons_by_key.get(key) or {}
        if not prod and not cons_map:
            if key in by_key:
                out.append(by_key[key])
            continue
        if not include_incomplete and (
            not prod or is_provisional_production(prod) or any(s not in cons_map for s in SECTIONS)
        ):
            continue
        if prod and is_provisional_production(prod):
            if not cons_map:
                # furnace-tab only month: keep out of history until a casting photo arrives
                continue
            sample = next(iter(cons_map.values()))
            production = mg.ProductionStats(
                missing=[f"آمار تولید ({NEEDS_CASTING_NOTE_FA}) — ردیف تب کوره موقت است"]
            )
            year, month = prod.get("year") or sample.get("year"), prod.get("month") or sample.get("month")
            label = prod.get("period_label") or sample.get("period_label") or key
            sort_key = prod.get("sort_key") or period_sort_key(year, month, key)
            actor = sample.get("actor_display_name") or ""
            source = sample.get("source") or ""
            jalali = sample.get("jalali_date") or ""
            rid = int(sample["id"])
        elif prod:
            production = _production_from_row(prod)
            year, month = prod.get("year"), prod.get("month")
            label = prod.get("period_label") or key
            sort_key = prod.get("sort_key") or period_sort_key(year, month, key)
            actor = prod.get("actor_display_name") or ""
            source = prod.get("source") or ""
            jalali = prod.get("jalali_date") or ""
            # v1.7.22: a month derived only from the section files has no stored row (id None)
            rid = int(prod["id"]) if prod.get("id") else int(next(iter(cons_map.values()))["id"]) if cons_map else 0
        else:
            production = mg.ProductionStats()
            sample = next(iter(cons_map.values()))
            year, month = sample.get("year"), sample.get("month")
            label = sample.get("period_label") or key
            sort_key = sample.get("sort_key") or period_sort_key(year, month, key)
            actor = sample.get("actor_display_name") or ""
            source = sample.get("source") or ""
            jalali = sample.get("jalali_date") or ""
            rid = int(sample["id"])
        consumptions = {
            sec: _consumption_from_row(cons_map[sec]) for sec in SECTIONS if sec in cons_map
        }
        out.append(
            mgh.MonthRecord(
                id=rid,
                period_key=key,
                label=label,
                kind="month",
                year=year,
                month=month,
                sort_key=sort_key,
                production=production,
                consumptions=consumptions,
                jalali_date=jalali,
                actor=actor,
                source=source,
            )
        )
    out.sort(key=lambda m: m.sort_key or "")
    try:  # partial month (data up to day X) → X days + «مهر ۱۴۰۵ (۲۹ روز، تا ۰۷/۲۹)»
        from services import period_select as ps

        latest = ps.latest_data_date(db)
        for r in out:
            if r.kind == "month" and r.year and r.month:
                cov, upto = ps.coverage(int(r.year), int(r.month), latest)
                r.days = cov  # type: ignore[attr-defined]
                if upto:
                    r.label = ps.month_label(int(r.year), int(r.month), latest)
    except Exception:  # noqa: BLE001
        pass
    return out


# ---------------------------------------------------------------- range selection
@dataclass
class RangeSpec:
    kind: str  # last_n | custom (month range) | days | months
    n_months: int | None = None
    start: tuple[int, int] | None = None  # (year, month)
    end: tuple[int, int] | None = None
    label_fa: str = ""
    n_days: int | None = None
    date_from: tuple[int, int, int] | None = None  # (y, m, d) for kind=days
    date_to: tuple[int, int, int] | None = None
    months: list[tuple[int, int]] | None = None  # kind=months
    basis: dict | None = None  # filled by filter_months_by_range


def range_last_n(n: int) -> RangeSpec:
    from services.period_select import PRESET_DAYS, fa

    days = PRESET_DAYS.get(int(n), int(n) * 30)
    lab = {3: "۳ ماه اخیر", 6: "۶ ماه اخیر", 12: "یک سال اخیر"}.get(int(n), f"{fa(n)} ماه اخیر")
    return RangeSpec(kind="last_n", n_months=n, n_days=days, label_fa=f"{lab} ({fa(days)} روز)")


def range_days(n_days: int) -> RangeSpec:
    from services.period_select import fa

    return RangeSpec(kind="days", n_days=int(n_days), label_fa=f"{fa(n_days)} روز اخیر")


def range_dates(a: tuple[int, int, int], b: tuple[int, int, int]) -> RangeSpec:
    from services.period_select import fmt_date, jd

    if b < a:
        a, b = b, a
    return RangeSpec(
        kind="days", date_from=a, date_to=b, label_fa=f"از {fmt_date(jd(*a))} تا {fmt_date(jd(*b))}"
    )


def range_months(months: list[tuple[int, int]]) -> RangeSpec:
    ms = sorted(set((int(y), int(m)) for y, m in months))
    return RangeSpec(
        kind="months", months=ms, start=ms[0], end=ms[-1],
        label_fa="ماه‌های انتخابی: " + "، ".join(format_month_year(y, m, named=True) for y, m in ms),
    )


def range_custom(start: tuple[int, int], end: tuple[int, int]) -> RangeSpec:
    return RangeSpec(
        kind="custom",
        start=start,
        end=end,
        label_fa=f"از {format_month_year(*start, named=True)} تا {format_month_year(*end, named=True)}",
    )


def spec_to_dict(spec: RangeSpec) -> dict:
    return {k: getattr(spec, k) for k in (
        "kind", "n_months", "start", "end", "label_fa", "n_days", "date_from", "date_to", "months")}


def spec_from_dict(raw: dict) -> RangeSpec:
    k = raw.get("kind")
    if k == "custom" and raw.get("start") and raw.get("end"):
        return range_custom(tuple(raw["start"]), tuple(raw["end"]))
    if k == "months" and raw.get("months"):
        return range_months([tuple(x) for x in raw["months"]])
    if k == "days" and raw.get("date_from") and raw.get("date_to"):
        return range_dates(tuple(raw["date_from"]), tuple(raw["date_to"]))
    if k == "days" and raw.get("n_days"):
        return range_days(int(raw["n_days"]))
    return range_last_n(int(raw.get("n_months") or 3))


def future_error_fa(spec: RangeSpec) -> str | None:
    """Historical reports cannot include future months/dates (forecast is not restricted)."""
    from services.period_select import fmt_date, is_future_month, jd, today

    t = today()
    yms: list[tuple[int, int]] = list(spec.months or [])
    if spec.kind == "custom" and spec.start and spec.end:
        yms += [spec.start, spec.end]
    bad = [ym for ym in yms if is_future_month(*ym, t)]
    if bad:
        return "🔒 ماه آینده در گزارش سابقه قابل انتخاب نیست: " + "، ".join(
            format_month_year(y, m, named=True) for y, m in sorted(set(bad))
        )
    if spec.date_to and jd(*spec.date_to) > t:
        return f"🔒 تاریخ آینده قابل انتخاب نیست (امروز {fmt_date(t)})."
    return None


def parse_range_choice(text: str) -> RangeSpec | None:
    """«۳ ماهه» / «۶ ماهه» / «یکساله» / «۹۰ روز» / «1405/05/01 تا 1405/07/29» / «از مهر ۱۴۰۵ تا آذر ۱۴۰۵»."""
    s = mg.normalize_text(text)
    if not s:
        return None
    en = s.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))
    dates = re.findall(r"(\d{4})/(\d{1,2})/(\d{1,2})", en)
    if len(dates) >= 2:
        return range_dates(tuple(map(int, dates[0])), tuple(map(int, dates[1])))
    m = re.fullmatch(r"(\d{1,4})\s*روز(\s*اخیر)?|(\d{1,4})", en.strip())
    if m:
        n = int(m.group(1) or m.group(3))
        if 1 <= n <= 3660:
            return range_days(n)
    if re.search(r"۳\s*ماه|3\s*ماه|سه\s*ماه", s) or s in {"۳ ماهه", "3 ماهه"}:
        return range_last_n(3)
    if re.search(r"۶\s*ماه|6\s*ماه|شش\s*ماه", s) or s in {"۶ ماهه", "6 ماهه"}:
        return range_last_n(6)
    if re.search(r"۱۲\s*ماه|12\s*ماه|یک\s*سال|1\s*سال|سالانه|یکساله", s) or s in {"یکساله", "سالیانه"}:
        return range_last_n(12)
    from bot.jalali import parse_month_year_range, parse_month_year_token

    rng = parse_month_year_range(s)
    if rng:
        return range_custom(rng[0], rng[1])
    tok = parse_month_year_token(s)
    if tok:
        return range_custom(tok, tok)
    return None


def _scale_record(rec: mgh.MonthRecord, f: float) -> mgh.MonthRecord:
    import copy

    out = copy.deepcopy(rec)
    if f >= 0.999999:
        return out
    p = out.production
    for sec in SECTIONS:
        attr = f"{sec}_tons"
        if getattr(p, attr, None):
            setattr(p, attr, float(getattr(p, attr)) * f)
    for c in out.consumptions.values():
        if c.tundish_count is not None:
            c.tundish_count = float(c.tundish_count) * f
        if c.melt_count is not None:
            c.melt_count = float(c.melt_count) * f
        for ml in c.materials:
            if ml.quantity is not None:
                ml.quantity = float(ml.quantity) * f
    return out


def _window_for(spec: RangeSpec, latest: Any):
    from services import period_select as ps

    if spec.kind == "last_n":
        return ps.preset_window(latest, int(spec.n_months or 3))
    if spec.kind == "days" and spec.n_days and not spec.date_from:
        return ps.days_window(latest, int(spec.n_days))
    if spec.kind == "days":
        a, b = ps.jd(*spec.date_from), ps.jd(*spec.date_to)
        return ps.Window(a, b, spec.label_fa)
    if spec.kind == "months":
        return ps.months_window(spec.months or [], latest)
    y1, m1 = spec.start
    y2, m2 = spec.end
    if (y2, m2) < (y1, m1):
        y1, m1, y2, m2 = y2, m2, y1, m1
    ms, y, m = [], y1, m1
    while (y, m) <= (y2, m2):
        ms.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    w = ps.months_window(ms, latest)
    w.label = spec.label_fa
    return w


def filter_months_by_range(
    months: list[mgh.MonthRecord], spec: RangeSpec, *, db: Any = None, latest: Any = None
) -> tuple[list[mgh.MonthRecord], list[str]]:
    """Return (selected months, warning lines). Day windows prorate a month by overlap/covered
    days; a partial month (data up to day X) counts X days. Months with no data are excluded."""
    from services import period_select as ps

    if latest is None:
        latest = ps.latest_data_date(db) if db is not None else ps.today()
    win = _window_for(spec, latest)
    dated = [m for m in months if m.kind == "month" and m.year and m.month]
    dated.sort(key=lambda m: (int(m.year), int(m.month)))
    warns: list[str] = []
    selected: list[mgh.MonthRecord] = []
    parts: list[str] = []
    total_days = 0
    pick = set(win.months or [])
    for rec in dated:
        y, m = int(rec.year), int(rec.month)
        cov, _upto = ps.coverage(y, m, latest)
        if cov <= 0:
            continue
        if pick:
            if (y, m) not in pick:
                continue
            overlap = cov
        else:
            ms, me = ps.jd(y, m, 1), ps.jd(y, m, cov)
            a, b = max(ms, win.start), min(me, win.end)
            overlap = (b.togregorian() - a.togregorian()).days + 1 if b >= a else 0
        if overlap <= 0:
            continue
        nr = _scale_record(rec, overlap / cov)
        nr.label = ps.month_label(y, m, latest, overlap)
        nr.days = overlap  # type: ignore[attr-defined]
        selected.append(nr)
        parts.append(nr.label)
        total_days += overlap
    # expected months (calendar) in window, up to latest data month
    expected = []
    if pick:
        expected = sorted(pick)
    else:
        y, m = win.start.year, win.start.month
        while (y, m) <= (win.end.year, win.end.month):
            expected.append((y, m))
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    have = {(int(r.year), int(r.month)) for r in selected}
    missing = [format_month_year(y, m, named=True) for y, m in expected if (y, m) not in have]
    if missing:
        warns.append("ماه‌های بدون داده در بازه (کنار گذاشته شد، صفر منظور نشد): " + "، ".join(missing))
    spec.basis = {
        "window": win.label,
        "start": ps.fmt_date(win.start),
        "end": ps.fmt_date(win.end),
        "days": total_days,
        "requested_days": win.days if (spec.kind == "last_n" or (spec.kind == "days" and not spec.date_from)) else None,
        "parts": parts,
    }
    for mrec in selected:
        miss = []
        if mrec.production.total_tons <= 0:
            if any(NEEDS_CASTING_NOTE_FA in x for x in (mrec.production.missing or [])):
                miss.append(f"تولید — {NEEDS_CASTING_NOTE_FA}")
            else:
                miss.append("تولید")
        for sec in SECTIONS:
            if sec not in mrec.consumptions:
                if mrec.production.total_tons > 0 and mrec.tons(sec) <= 0:
                    continue  # section not produced that month (e.g. bloom 0) — not missing
                miss.append(mg.SECTION_LABEL_FA[sec])
        if miss:
            warns.append(f"{mrec.label}: ناقص ({'، '.join(miss)})")
    if db is not None:
        for y, m in sorted(have):
            w = heat_alert_fa(db, f"m:{y:04d}-{m:02d}")
            if w:
                warns.append(w)
    return selected, warns


# ---------------------------------------------------------------- heat cross-check
HEAT_ALERT_PCT = 2.0
HEAT_ALERT_WHY_FA = (
    "لاگ سکوئنس ذوب را هنگام خروج از تاندیش می‌شمارد و «NO. HEAT» فایل‌های مصرف ماهیانه هنگام ثبت محصول؛ "
    "کمی بیشتر بودن عدد لاگ طبیعی است."
)


def heat_check(db: Any, period_key: str) -> dict | None:
    """{log, prod, pct} when both the sequence log and production stats have heats."""
    prod = usable_production(db, period_key)
    pm = float((prod or {}).get("melt_count") or 0)
    lm = 0.0
    for c in db.list_main_goal_consumption():
        if c.get("period_key") == period_key:
            lm += float(c.get("melt_count") or 0)
    if pm <= 0 or lm <= 0:
        return None
    return {"log": lm, "prod": pm, "pct": (lm - pm) / pm * 100.0, "alert": abs(lm - pm) / pm * 100.0 > HEAT_ALERT_PCT}


def heat_alert_fa(db: Any, period_key: str) -> str | None:
    hc = heat_check(db, period_key)
    if not hc or not hc["alert"]:
        return None
    from services.period_select import fa

    lab = period_key[2:].replace("-", "/") if period_key.startswith("m:") else period_key
    try:
        y, m = map(int, period_key[2:].split("-"))
        lab = format_month_year(y, m, named=True)
    except Exception:  # noqa: BLE001
        pass
    lg, pr, pc = fa(f"{hc['log']:,.0f}"), fa(f"{hc['prod']:,.0f}"), fa(f"{hc['pct']:+.1f}")
    return (
        f"اختلاف ذوب {lab}: لاگ سکوئنس {lg} در برابر NO. HEAT فایل‌های مصرف ماهیانه {pr} ({pc}٪، بیش از ۲٪). "
        f"{HEAT_ALERT_WHY_FA} اختلاف بیش از ۲٪ را بررسی کنید."
    )


# ---------------------------------------------------------------- range report
def scenario_range_report(
    model: mgh.HistoryModel,
    spec: RangeSpec,
    *,
    warnings: list[str] | None = None,
) -> mgh.ScenarioResult:
    """Materials-vs-steel report for an aggregated DB range (rates from those months)."""
    if model.n_months == 0:
        return mgh._no_history()
    warns = list(warnings or []) + model.warnings()
    # Use historical pooled rates; present tonnage / tundish / materials for the window
    tons_by_sec = {sec: model.sections[sec].total_tons for sec in SECTIONS}
    tundish_by_sec: dict[str, float | None] = {}
    for sec in SECTIONS:
        sm = model.sections[sec]
        tundish_by_sec[sec] = sm.total_tundish if sm.total_tundish else None

    plan_rows = []
    for sec in SECTIONS:
        sm = model.sections[sec]
        plan_rows.append(
            {
                "بخش": mg.SECTION_LABEL_FA[sec],
                "تناژ_بازه": mgh._r(sm.total_tons, 1),
                "تاندیش_بازه": mgh._r(sm.total_tundish, 1) if sm.total_tundish else "—",
                "ذوب_بازه": mgh._r(sm.total_melts, 0) if sm.total_melts else "—",
                "تن_بر_تاندیش": mgh._r(sm.tons_per_tundish),
                "ذوب_بر_تاندیش": mgh._r(sm.heats_per_tundish),
                "میانگین_تناژ_ماهانه": mgh._r(sm.avg_monthly_tons, 1),
                "تناژ_روزانه": mgh._r(sm.total_tons / _section_days(model, sec)[0], 1)
                if _section_days(model, sec)[0] else "—",
                "ذوب_روزانه": mgh._r(sm.total_melts / _section_days(model, sec)[1], 2)
                if _section_days(model, sec)[1] and sm.total_melts else "—",
            }
        )
    all_days = sum(int(getattr(m, "days", 0) or 0) for m in model.months)
    ton_days = sum(int(getattr(m, "days", 0) or 0) for m in model.months if m.production.total_tons > 0)
    total = sum(tons_by_sec.values())
    plan_rows.append(
        {
            "بخش": "جمع",
            "تناژ_بازه": mgh._r(total, 1),
            "تاندیش_بازه": mgh._r(sum(model.sections[s].total_tundish for s in SECTIONS), 1),
            "ذوب_بازه": mgh._r(sum(model.sections[s].total_melts for s in SECTIONS), 0),
            "تن_بر_تاندیش": "—",
            "ذوب_بر_تاندیش": "—",
            "میانگین_تناژ_ماهانه": mgh._r(sum(model.sections[s].avg_monthly_tons for s in SECTIONS), 1),
            "تناژ_روزانه": mgh._r(sum(tons_by_sec.values()) / ton_days, 1) if ton_days else "—",
            "ذوب_روزانه": mgh._r(sum(model.sections[s].total_melts for s in SECTIONS) / all_days, 2)
            if all_days else "—",
        }
    )
    sections = [
        {
            "title": f"گزارش بازه — {spec.label_fa}",
            "columns": [
                "بخش", "تناژ_بازه", "تاندیش_بازه", "ذوب_بازه",
                "تن_بر_تاندیش", "ذوب_بر_تاندیش", "میانگین_تناژ_ماهانه",
                "تناژ_روزانه", "ذوب_روزانه",
            ],
            "rows": plan_rows,
        },
        {
            "title": "مواد مصرفی بازه (و نیاز معادل بر اساس نرخ)",
            "columns": mgh._NEED_COLS,
            "rows": mgh._material_need_rows(model, tons_by_sec, tundish_by_sec),
        },
        *mgh.history_sections(model),
    ]
    note_lines = mgh._base_notes(model) + mgh.section_rule_lines(model, SECTIONS) + [
        f"بازه گزارش: {spec.label_fa}",
        _actual_basis_fa(model, spec),
        "نرخ‌ها از تجمیع ماه‌های همین بازه در پایگاه داده محاسبه شده‌اند.",
    ] + warns
    sections.append(mgh._notes_section(note_lines))
    lines = [
        f"📊 گزارش هدف اصلی — {spec.label_fa}",
        _actual_basis_fa(model, spec),
        f"جمع تناژ: {total:,.0f} تن"
        + (f" | {total / ton_days:,.0f} تن در روز ({ton_days} روز دارای آمار تولید)" if ton_days else ""),
    ]
    for sec in SECTIONS:
        sm = model.sections[sec]
        lines.append(
            f"• {mg.SECTION_LABEL_FA[sec]}: {sm.total_tons:,.0f} تن، "
            f"تاندیش {_fmtn(round(sm.total_tundish, 1))}" if sm.total_tundish else
            f"• {mg.SECTION_LABEL_FA[sec]}: {sm.total_tons:,.0f} تن، تاندیش —"
        )
    lines += [f"⚠ {w}" for w in warns]
    return mgh.ScenarioResult(
        ok=True,
        error_fa=None,
        kind="range",
        title=f"{mg.TITLE_FA} — گزارش بازه",
        subtitle=f"{_actual_basis_fa(model, spec)} | {model.n_months} ماه از سابقهٔ ذخیره‌شده",
        sections=sections,
        summary="\n".join(lines),
        warnings=warns,
        params={"range_kind": spec.kind, "n_months": spec.n_months, "start": spec.start, "end": spec.end,
                "n_days": spec.n_days, "date_from": spec.date_from, "date_to": spec.date_to,
                "months": spec.months, "basis": spec.basis},
        total_tons=total,
    )


def _section_days(model: Any, sec: str) -> tuple[int, int]:
    """(days with tonnage, days with sequence data) for per-day rates (actual covered days)."""
    td = hd = 0
    for m in model.months:
        d = int(getattr(m, "days", 0) or 0)
        if not d:
            continue
        if m.tons(sec) > 0:
            td += d
        if sec in m.consumptions and (m.consumptions[sec].melt_count or m.consumptions[sec].tundish_count):
            hd += d
    return td, hd


def _actual_basis_fa(model: Any, spec: Any) -> str:
    """«مبنا: ۸۸ روز واقعی (… ) — درخواست: ۳ ماه اخیر (۹۰ روز)» or legacy month basis."""
    from analytics.tundish import basis_label_fa

    b = getattr(spec, "basis", None)
    if b:
        from services.period_select import fa

        if not b.get("parts"):
            return f"مبنا: بدون دادهٔ ثبت‌شده — درخواست: {spec.label_fa}"
        req = f"درخواست: {spec.label_fa}"
        if b.get("requested_days"):
            req += f" ({b['start']} تا {b['end']})"
        return (
            f"مبنا: {fa(b['days'])} روز دارای داده — " + "، ".join(b["parts"]) + f" — {req}؛ "
            "ماه‌های بدون داده کنار گذاشته شد (صفر منظور نشد)"
        )

    yms = []
    for m in model.months:
        ym = (getattr(m, "year", None), getattr(m, "month", None))
        if ym[0] and ym[1]:
            yms.append((int(ym[0]), int(ym[1])))
    lab = basis_label_fa(yms, spec.label_fa).replace("روز؛ فقط ماه‌های دارای داده", "روز؛ فقط ماه‌های ثبت‌شده")
    return lab


def build_range_report(
    db: Any,
    spec: RangeSpec,
    *,
    inventory: pd.DataFrame | None = None,
    require_complete: bool = False,
) -> tuple[mgh.HistoryModel, mgh.ScenarioResult, list[str]]:
    months = load_history_from_db(db, include_incomplete=not require_complete)
    selected, warns = filter_months_by_range(months, spec, db=db)
    model = mgh.build_history_model(selected, inventory)
    result = scenario_range_report(model, spec, warnings=warns)
    return model, result, warns


def store_sequences_from_excel(
    db: Any,
    path: Path | str,
    *,
    user: dict,
    source: str,
    filename: str | None = None,
    section: str | None = None,
) -> InputStoreOutcome:
    """Parse post-cast sequence log → sequence rows + consumption aggregate.

    Rows are split by (start month × machine section) — a multi-month / multi-section log
    stores each (month, section) separately (replacing that pair only). ``section`` applies
    only to single-section files (see ``split_rows_by_period_section``).
    """
    from services import main_goal_sequences as seq

    path = Path(path)
    parsed = seq.parse_sequence_excel(path)
    if not parsed.ok:
        return InputStoreOutcome(ok=False, error_fa=parsed.error_fa or "خواندن سکوئنس ناموفق")
    if not (section or parsed.section):
        return InputStoreOutcome(ok=False, error_fa="بخش (اسلب/بلوم/بیلت) از فایل تشخیص داده نشد")
    groups, split_notes = seq.split_rows_by_period_section(parsed, section)
    if not groups:
        return InputStoreOutcome(ok=False, error_fa="هیچ ردیف سکوئنس با ماه/بخش معتبر یافت نشد")

    lines: list[str] = []
    touched: list[str] = []
    for (year, month, sec), rows in groups.items():
        period_key = f"m:{year:04d}-{month:02d}"
        label = format_month_year(year, month, named=True)
        n, agg = _store_sequence_group(
            db, path, period_key=period_key, period_label=label, year=year, month=month,
            section=sec, rows=rows, user=user, source=source, filename=filename,
            notes=split_notes,
        )
        if period_key not in touched:
            touched.append(period_key)
        lines.append(
            f"• {mg.SECTION_LABEL_FA[sec]} «{label}»: سکوئنس/تاندیش {n} | جمع ذوب {_fmtn(agg.get('melt_count') or 0)} | "
            f"تعویض شرود {_fmtn(agg.get('shroud_replacements') or 0)} | نازل بیرونی {_fmtn(agg.get('nozzle_replacements') or 0)}"
        )
    for pk in touched:
        sync_month_aggregate(db, pk, user=user, source=source)
    for pk in touched:
        w = heat_alert_fa(db, pk)
        if w:
            split_notes = [*split_notes, "⚠ " + w]
    last_key = touched[-1]
    last_label = next(format_month_year(y, m, named=True) for (y, m, _s) in reversed(list(groups)))
    head = (
        "✅ سکوئنس‌های تاندیش ذخیره شد"
        + (f" ({len(groups)} ماه×بخش):" if len(groups) > 1 else ":")
    )
    summary = "\n".join([head, *lines, *(t if t.startswith("⚠") else f"ℹ {t}" for t in split_notes)])
    return InputStoreOutcome(
        ok=True,
        period_key=last_key,
        period_label=last_label,
        summary=summary,
        missing_parts=_missing_parts(db, last_key),
    )


def _store_sequence_group(
    db: Any,
    path: Path,
    *,
    period_key: str,
    period_label: str,
    year: int,
    month: int,
    section: str,
    rows: list,
    user: dict,
    source: str,
    filename: str | None,
    notes: list[str],
) -> tuple[int, dict]:
    sec = section
    dest_dir = UPLOAD_DIR / HISTORY_DIR_NAME / _safe_dir(period_key)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{sec}_sequences.xlsx"
    try:
        if path.resolve() != dest.resolve():
            shutil.copy2(path, dest)
    except OSError:
        dest = path

    now = tehran_now()
    meta = {
        "period_label": period_label,
        "year": year,
        "month": month,
        "source_path": str(dest),
        "source_filename": filename or path.name,
        "source": source,
        "bale_user_id": user["bale_user_id"],
        "actor_display_name": user.get("display_name"),
        "jalali_date": format_date(now),
    }
    row_dicts = [
        {
            "machine": r.machine,
            "tundish_no": r.tundish_no,
            "operator": r.operator,
            "melt_count": r.melt_count,
            "sequence_minutes": r.sequence_minutes,
            "isg": r.isg,
            "first_melt_no": r.first_melt_no,
            "first_cast_start": r.first_cast_start,
            "last_melt_no": r.last_melt_no,
            "last_cast_end": r.last_cast_end,
            "shroud_replaced": r.shroud_replaced,
            "outer_nozzle_replaced": r.outer_nozzle_replaced,
            "tube_changer": r.tube_changer,
        }
        for r in rows
    ]
    n = db.replace_main_goal_sequences(
        period_key=period_key, section=sec, rows=row_dicts, meta=meta
    )
    agg = db.aggregate_sequences(period_key, sec)
    # Also upsert consumption aggregate (tundish_count = sequence rows)
    materials = [
        {
            "name": "تعویض شرود",
            "quantity": float(agg.get("shroud_replacements") or 0),
            "unit": "عدد",
            "sort_order": 0,
        },
        {
            "name": "تعویض نازل بیرونی",
            "quantity": float(agg.get("nozzle_replacements") or 0),
            "unit": "عدد",
            "sort_order": 1,
        },
    ]
    melt_sum = sum(float(r.melt_count or 0) for r in rows)
    db.upsert_main_goal_consumption(
        period_key=period_key,
        period_label=period_label,
        year=year,
        month=month,
        sort_key=period_sort_key(year, month, period_key),
        section=sec,
        tundish_count=float(agg.get("tundish_count") or n),
        melt_count=float(agg.get("melt_count") or 0),
        patch_count=None,
        renovate_count=None,
        source_path=str(dest),
        source_filename=filename or path.name,
        notes_json=json.dumps(
            [f"{n} سکوئنس، جمع ذوب {_fmtn(melt_sum)}", *notes, f"از لاگ سکوئنس ({n} ردیف)"],
            ensure_ascii=False,
        ),
        missing_json=json.dumps([], ensure_ascii=False),
        bale_user_id=user["bale_user_id"],
        actor_display_name=user.get("display_name"),
        source=source,
        created_at_tehran=now.isoformat(),
        jalali_date=format_date(now),
        materials=materials,
    )
    return n, agg
