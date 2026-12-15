"""Canonical منبع اصلی (product_inventory) load / upsert / add / persist.

Shared by Bale bot settings and the web dashboard so cleaned extracts stay
in sync. Reports always read the latest cleaned extract via analytics.frames.
"""
from __future__ import annotations

from services.units import fmt_num as _fmtn
import logging
import shutil
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from analytics.frames import (
    PRIMARY_INVENTORY_TYPE,
    resolve_primary_inventory_path,
)
from config import REQUIRED_COLUMNS, UPLOAD_DIR
from db.models import Database
from excel.processor import (
    _fa_text,
    _is_blank,
    _normalize_columns,
    _normalize_key_part,
    merge_clean_frames,
    write_clean_excel,
)
from excel.work_order import (
    GROUP_LABELS_FA,
    UNKNOWN_GROUP,
    group_for_work_order,
)

logger = logging.getLogger(__name__)

INVENTORY_COLUMNS: list[str] = list(REQUIRED_COLUMNS["product_inventory"])

# Short Persian format hints shown next to the label in «➕ افزودن رکورد» prompts
FIELD_HINTS_FA: dict[str, str] = {
    "category_code": " (کد دسته ۴ رقمی، مثال: 1201)",
    "id": " (شناسهٔ کامل کالا؛ ۴ رقم اول = کد دسته)",
    "quantity": " (عدد)",
    "work_order": " (۱۰ رقم)",
}

FIELD_LABELS_FA: dict[str, str] = {
    "category_code": "کد دسته بندی",
    "id": "شناسه مواد",
    "product_name": "شرح کالا",
    "work_order": "شماره دستور کار",
    "usage_location": "محل استفاده",
    "keyword": "کلید واژه",
    "quantity": "موجودی",
    "priority": "اولویت",
    "contractor_or_company": "تأمین‌کننده",
    "origin": "سازنده",
    "shared": "اشتراکی",
    "critical_point": "نقطه بحرانی",
    "unit": "واحد",
    "item_nature": "ماهیت کالا",
    "casting_floor": "سطح ریخته گری",
    "billet_renovation": "نوسازی تاندیش بیلت",
    "billet_patching": "پچینگ تاندیش بیلت",
    "bloom_renovation": "نوسازی تاندیش بلوم",
    "bloom_patching": "پچینگ تاندیش بلوم",
    "slab_renovation": "نوسازی تاندیش اسلب",
    "slab_patching": "پچینگ تاندیش اسلب",
    "rate_group": "گروه نرخ مشترک (ادغام)",
}

# v1.7.20 «ماهیت کالا»: free text in منبع اصلی; mapped (when possible) onto the plant
# «مصرف» dashboard buckets. Unknown values stay as typed and map to None.
NATURE_BUCKETS: tuple[str, ...] = ("COATING", "CASTABLE", "BRICK", "SPECIAL BRICK")
_NATURE_ALIASES: dict[str, str] = {
    "coating": "COATING", "کوتینگ": "COATING", "پوشش": "COATING", "پوششی": "COATING",
    "castable": "CASTABLE", "کستبل": "CASTABLE", "کاستبل": "CASTABLE", "بتن": "CASTABLE", "بتون": "CASTABLE",
    "brick": "BRICK", "آجر": "BRICK",
    "special brick": "SPECIAL BRICK", "specialbrick": "SPECIAL BRICK", "special-brick": "SPECIAL BRICK",
    "آجر ویژه": "SPECIAL BRICK", "آجر خاص": "SPECIAL BRICK", "قطعات ویژه": "SPECIAL BRICK",
}


def nature_bucket(value: object) -> str | None:
    """«ماهیت کالا» → COATING / CASTABLE / BRICK / SPECIAL BRICK (None when unknown/blank)."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    text = " ".join(str(value).replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ").split()).casefold()
    if not text:
        return None
    if text in _NATURE_ALIASES:
        return _NATURE_ALIASES[text]
    if "special" in text or "ویژه" in text:
        return "SPECIAL BRICK"
    for key, bucket in _NATURE_ALIASES.items():
        if key in text:
            return bucket
    return None


def is_excluded_from_monthly_stats(value: object) -> bool:
    """True when «ماهیت کالا» is «0»: the item is outside our cost center.

    Such an item stays in stock, critical items, needs, inbound, requests, and
    item-level consumption queries. It is left out only of the monthly
    consumption report's groupings and totals (خلاصه مصرفی ماهیانه).
    """
    if value is None:
        return False
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    text = str(value).strip().translate(str.maketrans("۰٠", "00"))
    return text == "0"


def monthly_stats_exclude_ids(inventory: pd.DataFrame | None) -> set[str]:
    """Usable ids whose ماهیت کالا is «0» (to drop from the monthly summary only)."""
    from excel.id_parse import is_usable_material_id

    if inventory is None or getattr(inventory, "empty", True):
        return set()
    if "item_nature" not in inventory.columns or "id" not in inventory.columns:
        return set()
    out: set[str] = set()
    for _, row in inventory.iterrows():
        if not is_excluded_from_monthly_stats(row.get("item_nature")):
            continue
        iid = _norm_id(row.get("id"))
        if iid and is_usable_material_id(row.get("id")):
            out.add(iid)
    return out


# File phrases for محل استفاده do NOT use ZWNJ (ریخته گری, not ریخته‌گری).
# Casting-floor shroud labels stay distinct from tundish اسلب/بلوم/بیلت.
SHROUD_SLAB_LABEL = "سطح ریخته گری اسلب"
SHROUD_BLOOM_LABEL = "سطح ریخته گری بلوم"
SHROUD_BILLET_LABEL = "سطح ریخته گری بیلت"
SHROUD_CASTING_LABELS = (
    SHROUD_SLAB_LABEL,
    SHROUD_BLOOM_LABEL,
    SHROUD_BILLET_LABEL,
)
# Default shroud label (these plant items are slab). Kept name for callers.
SHROUD_LOCATION_LABEL = SHROUD_SLAB_LABEL
# Previous single label (with ZWNJ) — recognized, never written again.
LEGACY_SHROUD_LOCATION_LABEL = "سطح ریخته‌گری"
LEGACY_SHROUD_LOCATION_LABEL_NO_ZWNJ = "سطح ریخته گری"
_SHROUD_BLOOM_BILLET_LABELS = frozenset({SHROUD_BLOOM_LABEL, SHROUD_BILLET_LABEL})

_LOCATION_ORDER = (
    "اسلب",
    "بلوم",
    "بیلت",
    "بلوم / بیلت",
    "بلوم/اسلب",
    *SHROUD_CASTING_LABELS,
    "سطح ریخته گری اسلب/بلوم",
    "سایر نواحی",
)

_SHROUD_NEEDLES = ("shroud", "شرود")
_SHROUD_GROUP_BY_TUNDISH = {
    "slab": SHROUD_SLAB_LABEL,
    "bloom": SHROUD_BLOOM_LABEL,
    "billet": SHROUD_BILLET_LABEL,
}


def _is_shroud_name(value: object) -> bool:
    """True when product/material name mentions shroud / شرود (case-insensitive)."""
    text = _cell_str(value)
    if not text:
        return False
    folded = text.casefold()
    return any(needle.casefold() in folded or needle in text for needle in _SHROUD_NEEDLES)


def _norm_id(value: object) -> str:
    return _normalize_key_part(value)


def _cell_str(value: object) -> str:
    """Normalize yeh/kaf and extra spaces. Does not rewrite محل استفاده phrases."""
    return _fa_text(value)


def _canon_location(value: object) -> str:
    """Location key for comparisons: ZWNJ becomes a space, then spaces collapse.

    Storage keeps the file phrase. «سطح ریخته‌گری اسلب» matches «سطح ریخته گری اسلب».
    """
    return " ".join(_cell_str(value).replace("\u200c", " ").split())


def _group_from_tundish_text(value: object) -> str | None:
    """slab/bloom/billet when tundish text names exactly one group, else None."""
    if _is_blank(value):
        return None
    text = _cell_str(value)
    if not text:
        return None
    folded = text.casefold()
    hits: list[str] = []
    if "بلوم" in text or "bloom" in folded:
        hits.append("bloom")
    if "بیلت" in text or "billet" in folded:
        hits.append("billet")
    if "اسلب" in text or "slab" in folded:
        hits.append("slab")
    if len(hits) == 1:
        return hits[0]
    return None


def shroud_location_label(name: object, tundish_type: object = None) -> str | None:
    """Casting-floor label for a shroud name, or None if the name is not a shroud.

    Bloom/billet only when tundish type says so. Otherwise «سطح ریخته گری اسلب»
    (no ZWNJ; matches the منبع اصلی file). Never returns plain اسلب/بلوم/بیلت.
    """
    if not _is_shroud_name(name):
        return None
    group = _group_from_tundish_text(tundish_type)
    if group in _SHROUD_GROUP_BY_TUNDISH:
        return _SHROUD_GROUP_BY_TUNDISH[group]
    return SHROUD_SLAB_LABEL


def location_label_from_consumption_row(row: Mapping[str, Any] | pd.Series) -> str | None:
    """Pick the best محل استفاده label from a monthly/consumption row.

    Preference:
      0. material/product name contains shroud/شرود → سطح ریخته گری اسلب,
         or بلوم/بیلت casting-floor label when tundish type says so
      1. work_order → اسلب / بلوم / بیلت / سایر نواحی
      2. tundish_type (strip «تاندیش » / map known labels)
      3. non-numeric domain text (skip bare category codes)
    """
    get = row.get if hasattr(row, "get") else None

    def _get(key: str):
        if get is not None:
            return get(key)
        try:
            return row[key]
        except Exception:  # noqa: BLE001
            return None

    name = _get("material_name") or _get("product_name")
    shroud_label = shroud_location_label(name, _get("tundish_type"))
    if shroud_label:
        return shroud_label

    group = group_for_work_order(_get("work_order"))
    if group:
        return GROUP_LABELS_FA.get(group) or group

    tt = _get("tundish_type")
    if not _is_blank(tt):
        text = _cell_str(tt)
        # Exact canonical «تاندیش اسلب» etc.
        for key, short in GROUP_LABELS_FA.items():
            if key == UNKNOWN_GROUP:
                continue
            if short in text or text.casefold() == key:
                return short
        if text.startswith("تاندیش "):
            text = text[len("تاندیش ") :].strip()
        return text or None

    domain = _get("domain")
    if not _is_blank(domain):
        d = _cell_str(domain)
        # Skip 4-digit category codes used as plant domain placeholders
        if d.isdigit() and len(d) <= 4:
            return None
        if d.casefold() in {"plant", "nan"}:
            return None
        return d
    return None


def build_usage_location_map(monthly_df: pd.DataFrame | None) -> dict[str, str]:
    """Map item id → unique usage locations joined with «، ».

    Order: اسلب، بلوم، بیلت، combined file phrases, then the three سطح ریخته گری
    labels, سایر نواحی, then leftovers. Any casting-floor shroud label wins alone
    (plain اسلب is dropped).
    """
    if monthly_df is None or monthly_df.empty or "id" not in monthly_df.columns:
        return {}
    buckets: dict[str, set[str]] = {}
    for _, row in monthly_df.iterrows():
        iid = _norm_id(row.get("id"))
        if not iid:
            # Fall back to material_name token before « - »
            name = _cell_str(row.get("material_name") or row.get("product_name"))
            if " - " in name:
                iid = _norm_id(name.split(" - ", 1)[0])
            else:
                continue
        from excel.id_parse import is_usable_material_id
        if not is_usable_material_id(iid):
            continue
        label = location_label_from_consumption_row(row)
        if not label:
            continue
        buckets.setdefault(iid, set()).add(label)

    out: dict[str, str] = {}
    for iid, labels in buckets.items():
        # Casting-floor shroud wins alone — never keep plain اسلب/بلوم/بیلت with it.
        casting = [lab for lab in SHROUD_CASTING_LABELS if lab in labels]
        if not casting and (
            LEGACY_SHROUD_LOCATION_LABEL in labels
            or LEGACY_SHROUD_LOCATION_LABEL_NO_ZWNJ in labels
        ):
            casting = [SHROUD_SLAB_LABEL]
        if casting:
            out[iid] = "، ".join(casting)
            continue
        ordered = [lab for lab in _LOCATION_ORDER if lab in labels]
        rest = sorted(lab for lab in labels if lab not in _LOCATION_ORDER)
        out[iid] = "، ".join([*ordered, *rest])
    return out


def ensure_inventory_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Guarantee REQUIRED_COLUMNS order (soft-missing → empty)."""
    out = df.copy() if df is not None else pd.DataFrame()
    for col in INVENTORY_COLUMNS:
        if col not in out.columns:
            if col == "priority":
                out[col] = 1
            elif col == "quantity":
                out[col] = pd.NA
            else:
                out[col] = ""
    return out[INVENTORY_COLUMNS]


def load_primary_frame(
    db: Database,
    *,
    bale_user_id: str | int | None = None,
) -> pd.DataFrame | None:
    """Load latest cleaned منبع اصلی as a DataFrame (English column keys)."""
    path = resolve_primary_inventory_path(db, bale_user_id=bale_user_id)
    if not path:
        return None
    from services.frame_cache import cached_frame

    try:
        df = cached_frame(path, "primary_raw", lambda: pd.read_excel(path, engine="openpyxl"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("load primary inventory failed (%s): %s", path, exc)
        return None
    if df is None or df.empty:
        return ensure_inventory_columns(pd.DataFrame())
    # English keys or Persian headers (re-export / old 7-col files).
    return ensure_inventory_columns(_normalize_columns(df))


SNAPSHOT_KEEP = 10


def snapshot_primary(path: Path, *, keep: int = SNAPSHOT_KEEP) -> Path | None:
    """Copy ``path`` to <dir>/snapshots/edit_snapshot_<UTC ts>.xlsx; prune to ``keep``.

    (Separate prefix: ``product_inventory_<extract id>.xlsx`` files there are inbound
    baselines and must never be pruned.)
    """
    from datetime import datetime, timezone

    try:
        snap_dir = path.parent / "snapshots"
        snap_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        snap = snap_dir / f"edit_snapshot_{ts}.xlsx"
        shutil.copy2(path, snap)
        snaps = sorted(snap_dir.glob("edit_snapshot_*.xlsx"))
        for old in snaps[:-keep]:
            old.unlink(missing_ok=True)
        # legacy single-slot snapshot from before phase 3
        (snap_dir / "product_inventory_before_edit.xlsx").unlink(missing_ok=True)
        return snap
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not snapshot inventory before edit: %s", exc)
        return None


def persist_primary_frame(
    db: Database,
    df: pd.DataFrame,
    *,
    bale_user_id: str | int,
    session_id: int | None = None,
    raw_path: str | Path | None = None,
) -> Path:
    """Rewrite cleaned Excel + register extract + point session inventory slot."""
    from excel.id_parse import apply_id_segment_rule

    # شناسه مواد is authoritative for پیمانکار/شرکت on every save (manual edits included).
    clean, _mism = apply_id_segment_rule(ensure_inventory_columns(df))
    uid = str(bale_user_id)
    session = db.get_or_create_session(uid)
    sid = int(session_id if session_id is not None else session["id"])

    dest_dir = UPLOAD_DIR / uid / str(sid) / "cleaned"
    dest_dir.mkdir(parents=True, exist_ok=True)
    clean_path = dest_dir / f"{PRIMARY_INVENTORY_TYPE}.xlsx"

    # Phase 3 item 19b: timestamped snapshot of the current factory-wide file before
    # every rewrite (in place or not); keep the newest SNAPSHOT_KEEP per folder.
    existing = resolve_primary_inventory_path(db, bale_user_id=uid)
    if existing and Path(existing).is_file():
        snapshot_primary(Path(existing))

    write_clean_excel(clean, clean_path, PRIMARY_INVENTORY_TYPE)

    raw = str(raw_path) if raw_path else str(clean_path)
    latest = db.get_latest_extracted_any(PRIMARY_INVENTORY_TYPE)
    if (
        raw_path is None
        and latest
        and str(latest.get("clean_path") or "") == str(clean_path)
    ):
        # record edit (upsert/add/delete) rewrote the same file → update the
        # existing extract row instead of piling up identical rows
        db.update_extracted(int(latest["id"]), row_count=int(len(clean)), columns=list(INVENTORY_COLUMNS))
    else:
        db.save_extracted(
            bale_user_id=uid,
            session_id=sid,
            file_type=PRIMARY_INVENTORY_TYPE,
            raw_path=raw,
            clean_path=str(clean_path),
            row_count=int(len(clean)),
            columns=list(INVENTORY_COLUMNS),
        )
    db.store_file_slot(uid, PRIMARY_INVENTORY_TYPE, str(clean_path))
    # every منبع اصلی change keeps the material-request catalog current (bot + web)
    from services.catalog_sync import sync_after_change

    sync_after_change(db, clean_path)
    return clean_path


def find_row_by_id(df: pd.DataFrame, item_id: str) -> tuple[int | None, dict[str, Any] | None]:
    """Return (index, row dict) for the first matching id."""
    target = _norm_id(item_id)
    if not target or df is None or df.empty or "id" not in df.columns:
        return None, None
    for idx, row in df.iterrows():
        if _norm_id(row.get("id")) == target:
            return int(idx) if isinstance(idx, (int,)) else idx, {
                col: row.get(col) for col in INVENTORY_COLUMNS if col in df.columns
            }
    return None, None


# ------------------------------------------------------------------ search (v1.7.9)
# ویرایش رکورد: کد چهار رقمی، آیدی کد، یا کلیدواژه/بخشی از شرح.
_SEARCH_DIGIT_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
SEARCH_LIMIT = 10
NO_ID_FA = "بدون آیدی"
CB_EDIT_PICK = "msep|"
EDIT_SEARCH_PROMPT_FA = (
    "رکورد را با یکی از این سه راه پیدا کنید:\n"
    "• کد چهار رقمی (مثلاً ۱۲۰۳ یا 1203)\n"
    "• آیدی کد\n"
    "• کلیدواژه یا بخشی از شرح کالا\n"
    "ارقام فارسی و عربی و حروف ي/ك پذیرفته می‌شود. "
    "اگر چند رکورد بماند، یکی را از دکمه‌ها انتخاب کنید. "
    "رکورد بدون آیدی هم پیدا و ویرایش می‌شود و می‌توان برایش آیدی گذاشت."
)
EDIT_SEARCH_MORE_FA = (
    "{total} رکورد پیدا شد. {limit} مورد اول نشان داده می‌شود؛ جستجو را دقیق‌تر کنید."
)


def normalize_search(value: object) -> str:
    """Digits, yeh/kaf, ZWNJ and spaces folded for lookup (not for stored text)."""
    if _is_blank(value):
        return ""
    if isinstance(value, float) and value.is_integer():
        text = str(int(value))
    elif isinstance(value, int) and not isinstance(value, bool):
        text = str(value)
    else:
        text = str(value)
    text = text.translate(_SEARCH_DIGIT_TRANS)
    text = text.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک")
    text = text.replace("\u200c", " ").replace("\u200d", "").replace("\ufeff", "")
    text = " ".join(text.split())
    if text.endswith(".0") and text[:-2].lstrip("-").isdigit():
        text = text[:-2]
    return text.casefold()


def _row_dict(df: pd.DataFrame, row: Any) -> dict[str, Any]:
    return {col: row.get(col) for col in INVENTORY_COLUMNS if col in df.columns}


def _code_key(value: object) -> str:
    text = normalize_search(value)
    if text.isdigit() and len(text) <= 4:
        return text.zfill(4)
    return text


def iter_inventory_rows(df: pd.DataFrame | None) -> list[dict[str, Any]]:
    """Positional rows so a blank-id record can be opened again."""
    if df is None or df.empty:
        return []
    hits: list[dict[str, Any]] = []
    for pos in range(len(df)):
        row = _row_dict(df, df.iloc[pos])
        iid = _cell_str(row.get("id"))
        hits.append({
            "pos": pos,
            "row": row,
            "id_key": normalize_search(iid) if iid else "",
            "code_key": _code_key(row.get("category_code")),
            "keyword_key": normalize_search(row.get("keyword")),
            "name_key": normalize_search(row.get("product_name")),
        })
    return hits


def row_at(df: pd.DataFrame | None, pos: int) -> tuple[Any, dict[str, Any] | None]:
    if df is None or df.empty or pos < 0 or pos >= len(df):
        return None, None
    return df.index[pos], _row_dict(df, df.iloc[pos])


def match_label(hit: Mapping[str, Any]) -> str:
    row = hit.get("row") or {}
    code = _cell_str(row.get("category_code")) or "—"
    iid = _cell_str(row.get("id")) or NO_ID_FA
    desc = _cell_str(row.get("product_name")) or _cell_str(row.get("keyword")) or "—"
    if len(desc) > 28:
        desc = desc[:27] + "…"
    label = f"{code} | {iid} | {desc}"
    return label if len(label) <= 60 else label[:59] + "…"


def search_inventory(df: pd.DataFrame | None, query: str, *, limit: int = SEARCH_LIMIT) -> dict[str, Any]:
    """Exact unique id, or exact unique 4-digit code, opens the record.

    Several rows with the same 4-digit code, or a keyword/description hit, come
    back as buttons (at most ``limit``).
    """
    q = normalize_search(query)
    hits = iter_inventory_rows(df)
    empty: dict[str, Any] = {"query": q, "exact": None, "matches": [], "total": 0, "more": False}

    def pack(items: list[dict[str, Any]], *, exact: dict[str, Any] | None = None) -> dict[str, Any]:
        shown = items[:limit]
        return {
            "query": q,
            "exact": exact,
            "matches": shown,
            "total": len(items),
            "more": len(items) > limit,
        }

    if not q or not hits:
        return empty
    id_hits = [h for h in hits if h["id_key"] and h["id_key"] == q]
    if len(id_hits) == 1:
        return pack(id_hits, exact=id_hits[0])
    if len(id_hits) > 1:
        return pack(id_hits)
    if q.isdigit() and len(q) == 4:
        code_hits = [h for h in hits if h["code_key"] == q]
        if len(code_hits) == 1:
            return pack(code_hits, exact=code_hits[0])
        if len(code_hits) > 1:
            return pack(code_hits)
    text_hits = [h for h in hits if q in h["keyword_key"] or q in h["name_key"]]
    return pack(text_hits)


def upsert_row(
    db: Database,
    item_id: str,
    updates: Mapping[str, Any],
    *,
    bale_user_id: str | int,
    row_pos: int | None = None,
) -> dict[str, Any]:
    """Update fields of an existing inventory row; persist cleaned extract.

    ``row_pos`` addresses a row that has no id yet. A new ``id`` must be unique.
    """
    df = load_primary_frame(db, bale_user_id=bale_user_id)
    if df is None or df.empty:
        raise ValueError("منبع اصلی هنوز آپلود نشده است.")
    idx = None
    current = None
    if row_pos is not None:
        idx, current = row_at(df, int(row_pos))
    if idx is None or current is None:
        idx, current = find_row_by_id(df, item_id)
    if idx is None or current is None:
        raise KeyError(f"ردیفی با شناسه «{item_id or 'بدون آیدی'}» یافت نشد.")
    if "id" in updates:
        new_id = _cell_str(updates.get("id")).translate(_SEARCH_DIGIT_TRANS)
        new_id = " ".join(new_id.replace("\u200c", " ").replace("\u200d", "").replace("\ufeff", "").split())
        target = normalize_search(new_id)
        if target:
            for hit in iter_inventory_rows(df):
                if hit["id_key"] == target and df.index[hit["pos"]] != idx:
                    raise ValueError(f"شناسه «{new_id}» از قبل برای رکورد دیگری ثبت شده است.")
        if "id" in df.columns and df["id"].dtype != object:
            df["id"] = df["id"].astype(object)
        df.at[idx, "id"] = new_id
    allowed = {k: v for k, v in updates.items() if k in INVENTORY_COLUMNS and k != "id"}
    for key, value in allowed.items():
        if key not in {"quantity", "priority"} and key in df.columns and df[key].dtype != object:
            # Text cells (e.g. an all-empty «نقطه بحرانی» column reads as float64 NaN):
            # widen to object so a string value can be stored.
            df[key] = df[key].astype(object)
        if key == "quantity":
            df.at[idx, key] = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
        elif key == "priority":
            raw = "" if value is None else str(value).strip()
            if not raw or raw.casefold() in {"nan", "none"}:
                df.at[idx, key] = 1
            else:
                try:
                    df.at[idx, key] = int(float(raw))
                except (TypeError, ValueError):
                    df.at[idx, key] = 1
        elif key == "category_code":
            text = _cell_str(value)
            if text.endswith(".0") and text[:-2].isdigit():
                text = text[:-2]
            if text.isdigit() and len(text) <= 4:
                text = text.zfill(4)
            df.at[idx, key] = text
        else:
            df.at[idx, key] = _cell_str(value)
    path = persist_primary_frame(db, df, bale_user_id=bale_user_id)
    saved_id = _cell_str(df.at[idx, "id"]) if "id" in df.columns else ""
    if saved_id:
        _, updated = find_row_by_id(df, saved_id)
    else:
        _, updated = row_at(df, int(row_pos) if row_pos is not None else -1)
    tracked = list(allowed) + (["id"] if "id" in updates else [])
    changes = [
        {"field": k, "before": _audit_val(current.get(k)), "after": _audit_val((updated or {}).get(k))}
        for k in tracked
        if _audit_val(current.get(k)) != _audit_val((updated or {}).get(k))
    ]
    return {"path": str(path), "row": updated or {}, "id": saved_id or _norm_id(item_id), "changes": changes}


def _audit_val(value: object) -> str:
    text = _cell_str(value)
    if text.casefold() in {"nan", "none"}:
        return ""
    if text.endswith(".0") and text[:-2].lstrip("-").isdigit():
        text = text[:-2]
    return text


def changes_fa(changes: list[dict[str, Any]], *, limit: int = 8) -> str:
    """«موجودی: 5 → 42؛ واحد: — → عدد» for the activity log (19b edit audit)."""
    parts = []
    for c in changes[:limit]:
        label = FIELD_LABELS_FA.get(c["field"], c["field"])
        parts.append(f"{label}: {c['before'] or '—'} → {c['after'] or '—'}")
    if len(changes) > limit:
        parts.append(f"و {len(changes) - limit} فیلد دیگر")
    return "؛ ".join(parts) or "بدون تغییر"


def add_row(
    db: Database,
    record: Mapping[str, Any],
    *,
    bale_user_id: str | int,
    allow_update: bool = False,
) -> dict[str, Any]:
    """Append a new inventory row.

    If ``id`` (شناسه مواد) already exists and ``allow_update`` is False, raises
    ValueError so bot/web can ask the user to confirm overwrite or edit instead.
    """
    item_id = _cell_str(record.get("id"))
    if not item_id:
        raise ValueError("شناسه (id) الزامی است.")
    df = load_primary_frame(db, bale_user_id=bale_user_id)
    if df is None:
        df = ensure_inventory_columns(pd.DataFrame())

    idx, _existing = find_row_by_id(df, item_id)
    if idx is not None and not allow_update:
        raise ValueError(
            f"شناسه «{item_id}» از قبل در منبع اصلی هست. "
            "برای ویرایش از «✏️ ویرایش رکورد» استفاده کنید یا با تأیید جایگزینی دوباره بفرستید."
        )
    row_data = {col: "" for col in INVENTORY_COLUMNS}
    row_data["priority"] = 1
    row_data["quantity"] = None
    for col in INVENTORY_COLUMNS:
        if col in record and record.get(col) is not None:
            row_data[col] = record.get(col)
    row_data["id"] = item_id
    # Normalize types
    for col in INVENTORY_COLUMNS:
        if col in {"quantity", "priority", "category_code"}:
            continue
        row_data[col] = _cell_str(row_data.get(col))
    cat = _cell_str(row_data.get("category_code"))
    if cat.endswith(".0") and cat[:-2].isdigit():
        cat = cat[:-2]
    if cat.isdigit() and len(cat) <= 4:
        cat = cat.zfill(4)
    row_data["category_code"] = cat
    try:
        row_data["quantity"] = float(pd.to_numeric(pd.Series([row_data.get("quantity")]), errors="coerce").iloc[0])
    except (TypeError, ValueError):
        row_data["quantity"] = None
    raw_priority = row_data.get("priority")
    raw_priority_text = "" if raw_priority is None else str(raw_priority).strip()
    if not raw_priority_text or raw_priority_text.casefold() in {"nan", "none"}:
        row_data["priority"] = 1
    else:
        try:
            row_data["priority"] = int(float(raw_priority_text))
        except (TypeError, ValueError):
            row_data["priority"] = 1

    if idx is not None:
        for col in INVENTORY_COLUMNS:
            df.at[idx, col] = row_data[col]
        action = "updated"
    else:
        df = pd.concat([df, pd.DataFrame([row_data])], ignore_index=True)
        action = "added"

    path = persist_primary_frame(db, ensure_inventory_columns(df), bale_user_id=bale_user_id)
    return {"path": str(path), "row": row_data, "id": item_id, "action": action}


def delete_row(db: Database, item_id: str, *, bale_user_id: str | int) -> dict[str, Any]:
    """Remove one inventory row by id (sanctioned path; callers log the activity).

    The previous cleaned file is kept as a snapshot by ``persist_primary_frame``.
    """
    df = load_primary_frame(db, bale_user_id=bale_user_id)
    if df is None or df.empty:
        raise ValueError("منبع اصلی هنوز آپلود نشده است.")
    idx, current = find_row_by_id(df, item_id)
    if idx is None or current is None:
        raise KeyError(f"ردیفی با شناسه «{item_id}» یافت نشد.")
    df = df.drop(index=idx).reset_index(drop=True)
    path = persist_primary_frame(db, df, bale_user_id=bale_user_id)
    return {"path": str(path), "row": current, "id": _norm_id(item_id)}


# ---- t213u/t214u/t215u: منبع اصلی is the user's reference file -------------------
# Stock / warehouse (inventory) uploads never introduce a 4-digit code that منبع اصلی
# lacks and never add a NEW کد 1800 (مازاد) row. New codes and new 1800 rows come
# only via the settings add-record form or a FULL منبع اصلی upload by an authorized
# user (owner/manager/responsible_officer) → ``allow_new_codes=True``.
# Updates of EXISTING ids are always fine.
SURPLUS_CATEGORY_CODE = "1800"


def _norm_code4(value: object) -> str:
    text = _cell_str(value)
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    if text.isdigit() and len(text) <= 4:
        text = text.zfill(4)
    return text


def filter_inventory_upload(
    old: pd.DataFrame | None,
    new: pd.DataFrame | None,
    *,
    allow_new_codes: bool,
) -> tuple[pd.DataFrame | None, list[dict[str, Any]]]:
    """Drop rows of an uploaded inventory frame that may not be auto-added.

    Rows whose id already exists in ``old`` (live منبع اصلی) always pass (stock /
    field updates). ``allow_new_codes`` = authorized FULL منبع اصلی upload: every
    new id passes, including new کد 1800 rows. Otherwise (stock / inventory upload)
    a NEW id is skipped when its code is 1800 or its 4-digit code is absent from ``old``.
    No live منبع اصلی yet (``old`` empty) → first load, nothing filtered.
    Returns (kept frame, skipped [{id, category_code, product_name, quantity, reason}]).
    """
    if new is None or new.empty or old is None or old.empty:
        return new, []
    from excel.id_parse import is_usable_material_id

    old_ids = {_norm_id(v) for v in old.get("id", [])} - {""}
    old_codes = {_norm_code4(v) for v in old.get("category_code", [])} - {""}
    old_id_counts: dict[str, int] = {}
    for v in old.get("id", []):
        k = _norm_id(v)
        if k:
            old_id_counts[k] = old_id_counts.get(k, 0) + 1
    keep_mask = []
    skipped: list[dict[str, Any]] = []
    for _, row in new.iterrows():
        iid = _norm_id(row.get("id"))
        code = _norm_code4(row.get("category_code"))
        reason = ""
        if not allow_new_codes and iid and (
            not is_usable_material_id(row.get("id")) or old_id_counts.get(iid, 0) > 1
        ):
            # v1.7.21: placeholder / non-unique ids never match or update source rows
            reason = "شناسه موقت است و موجودی انبار با آن هم‌خوانی داده نمی‌شود"
        elif iid not in old_ids and not allow_new_codes:
            if code == SURPLUS_CATEGORY_CODE:
                reason = "ردیف جدید کد 1800 (مازاد) — فقط با «افزودن رکورد» یا آپلود کامل منبع اصلی"
            elif code not in old_codes:
                reason = "کد ۴ رقمی در منبع اصلی نیست"
        keep_mask.append(not reason)
        if reason:
            skipped.append({
                "id": _cell_str(row.get("id")),
                "category_code": code,
                "product_name": _cell_str(row.get("product_name")),
                "quantity": row.get("quantity"),
                "reason": reason,
            })
    kept = new.loc[keep_mask].reset_index(drop=True)
    return kept, skipped


def skipped_rows_note_fa(skipped: list[dict[str, Any]], *, limit: int = 15) -> str:
    """Upload-summary lines for rows that were NOT added (Persian)."""
    if not skipped:
        return ""
    lines = [
        f"\n⛔ {len(skipped)} ردیف اضافه نشد (منبع اصلی مرجع است؛ کد جدید و ردیف جدید کد 1800 "
        "فقط با «افزودن رکورد» یا آپلود فایل کامل منبع اصلی توسط کاربر مجاز):"
    ]
    for r in skipped[:limit]:
        qty = r.get("quantity")
        qty_txt = "" if qty is None or (isinstance(qty, float) and pd.isna(qty)) else f"، موجودی {_fmtn(qty)}" if isinstance(qty, (int, float)) else f"، موجودی {qty}"
        name = f" {r['product_name'][:40]}" if r.get("product_name") else ""
        lines.append(f"• {r['id']} (کد {r['category_code'] or '—'}){name}{qty_txt} — {r['reason']}")
    if len(skipped) > limit:
        lines.append(f"… و {len(skipped) - limit} ردیف دیگر")
    return "\n".join(lines)


def apply_usage_locations(
    inv_df: pd.DataFrame,
    location_map: Mapping[str, str],
    *,
    only_blank: bool = False,
) -> tuple[pd.DataFrame, int]:
    """Set usage_location from map (by id). Returns (frame, updated_count)."""
    out = ensure_inventory_columns(inv_df)
    if not location_map:
        return out, 0
    norm_map = {_norm_id(k): v for k, v in location_map.items() if _norm_id(k)}
    if not norm_map:
        return out, 0
    updated = 0
    for idx, row in out.iterrows():
        iid = _norm_id(row.get("id"))
        from excel.id_parse import is_usable_material_id
        if not iid or not is_usable_material_id(row.get("id")) or iid not in norm_map:
            continue
        new_val = norm_map[iid]
        old_val = _cell_str(row.get("usage_location"))
        if only_blank and old_val:
            continue
        if old_val != new_val:
            out.at[idx, "usage_location"] = new_val
            updated += 1
    return out, updated


def _location_parts(value: object) -> list[str]:
    text = _cell_str(value)
    if not text:
        return []
    return [p.strip() for p in text.replace(",", "،").split("،") if p.strip()]


def _keeps_bloom_or_billet_floor(value: object) -> bool:
    """True when محل استفاده already names bloom/billet casting floor."""
    parts = [_canon_location(p) for p in _location_parts(value)]
    canon_labs = {_canon_location(lab) for lab in _SHROUD_BLOOM_BILLET_LABELS}
    if any(p in canon_labs for p in parts):
        return True
    text = _canon_location(value)
    return any(_canon_location(lab) in text for lab in _SHROUD_BLOOM_BILLET_LABELS)


def _is_casting_floor_location(value: object) -> bool:
    """True for one casting-floor label or a join of only those labels."""
    parts = [_canon_location(p) for p in _location_parts(value)]
    allowed = {_canon_location(lab) for lab in SHROUD_CASTING_LABELS}
    return bool(parts) and all(p in allowed for p in parts)


def _shroud_ids_with_bloom_or_billet(inv_df: pd.DataFrame) -> set[str]:
    """Inventory shroud ids whose محل استفاده is already bloom/billet casting floor."""
    protected: set[str] = set()
    if inv_df is None or inv_df.empty or "product_name" not in inv_df.columns:
        return protected
    for _, row in inv_df.iterrows():
        if not _is_shroud_name(row.get("product_name")):
            continue
        iid = _norm_id(row.get("id"))
        if not iid:
            continue
        if _keeps_bloom_or_billet_floor(row.get("usage_location")):
            protected.add(iid)
    return protected


def usage_map_keeping_shroud_floors(
    inv_df: pd.DataFrame,
    location_map: Mapping[str, str],
) -> dict[str, str]:
    """Copy of location_map safe to apply onto an inventory that contains shrouds.

    A shroud row that already has محل استفاده (the منبع اصلی file value) is
    left alone — monthly sync must not clobber it. Blank shroud rows may still
    receive a casting-floor label. A shroud id is never written back to plain اسلب.
    """
    if not location_map:
        return {}
    occupied: set[str] = set()
    shroud_ids: set[str] = set()
    if inv_df is not None and not inv_df.empty and "product_name" in inv_df.columns:
        for _, row in inv_df.iterrows():
            if not _is_shroud_name(row.get("product_name")):
                continue
            iid = _norm_id(row.get("id"))
            if not iid:
                continue
            shroud_ids.add(iid)
            if _cell_str(row.get("usage_location")):
                occupied.add(iid)
    out: dict[str, str] = {}
    for key, value in location_map.items():
        iid = _norm_id(key)
        if not iid or iid in occupied:
            continue
        label = _cell_str(value)
        if label in {LEGACY_SHROUD_LOCATION_LABEL, LEGACY_SHROUD_LOCATION_LABEL_NO_ZWNJ}:
            label = SHROUD_SLAB_LABEL
        if iid in shroud_ids and not _is_casting_floor_location(label):
            label = SHROUD_SLAB_LABEL
        if label:
            out[iid] = label
    return out


def force_shroud_usage_locations(inv_df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Fill blank shroud محل استفاده with «سطح ریخته گری اسلب».

    Any location already stored (file value, including plain اسلب or a
    casting-floor phrase) is kept. Does not invent bloom/billet rows.
    """
    out = ensure_inventory_columns(inv_df)
    if out.empty or "product_name" not in out.columns:
        return out, 0
    updated = 0
    for idx, row in out.iterrows():
        if not _is_shroud_name(row.get("product_name")):
            continue
        old_val = _cell_str(row.get("usage_location"))
        if old_val:
            continue
        out.at[idx, "usage_location"] = SHROUD_SLAB_LABEL
        updated += 1
    return out, updated


def sync_usage_from_monthly(
    db: Database,
    monthly_df: pd.DataFrame | None,
    *,
    bale_user_id: str | int,
) -> dict[str, Any]:
    """Merge usage_location onto matching ids in latest منبع اصلی (qty untouched)."""
    loc_map = build_usage_location_map(monthly_df)
    inv = load_primary_frame(db, bale_user_id=bale_user_id)
    if inv is None or inv.empty:
        return {
            "ok": False,
            "updated": 0,
            "mapped": len(loc_map),
            "reason": "no_inventory",
        }
    updated = 0
    new_inv = inv
    # Shroud rows that already have a file location are not overwritten.
    # Blank shroud ids still receive a casting-floor label, never plain اسلب.
    safe_map = usage_map_keeping_shroud_floors(inv, loc_map)
    if safe_map:
        new_inv, updated = apply_usage_locations(inv, safe_map, only_blank=False)
    # Only blank shroud rows are filled. A location already in منبع اصلی stays.
    new_inv, shroud_n = force_shroud_usage_locations(new_inv)
    updated += shroud_n
    if not loc_map and shroud_n == 0:
        return {"ok": True, "updated": 0, "mapped": 0, "reason": "no_locations"}
    if updated:
        path = persist_primary_frame(db, new_inv, bale_user_id=bale_user_id)
    else:
        path = resolve_primary_inventory_path(db, bale_user_id=bale_user_id)
    return {
        "ok": True,
        "updated": updated,
        "mapped": len(loc_map),
        "shroud_forced": shroud_n,
        "path": str(path) if path else None,
    }


def merge_inventory_preserving_usage(
    old: pd.DataFrame | None,
    new: pd.DataFrame | None,
) -> pd.DataFrame:
    """Upsert inventory rows; blank usage_location in new keeps previous by id."""
    return merge_clean_frames(old, new, PRIMARY_INVENTORY_TYPE)


def format_row_fa(row: Mapping[str, Any]) -> str:
    """Human-readable Persian dump of one inventory row."""
    lines = []
    for col in INVENTORY_COLUMNS:
        label = FIELD_LABELS_FA.get(col, col)
        val = row.get(col)
        if _is_blank(val):
            shown = "—"
        else:
            shown = _cell_str(val)
        lines.append(f"• {label}: {shown}")
    return "\n".join(lines)


# ------------------------------------------------------------------ ✏️ ویرایش رکورد (v1.7.0)
# بعد از ارسال شناسه و نمایش مشخصات فعلی، ربات «هر فیلد را جداگانه» می‌پرسد و منتظر پاسخ
# می‌ماند؛ پاسخ خالی (دکمهٔ «⏭ بدون تغییر»، «-» یا فقط فاصله) = همان مقدار قبلی. وب همین
# فیلدها را به همین ترتیب، هر کدام با مقدار فعلی، نشان می‌دهد و خانهٔ خالی = مقدار قبلی.
EDIT_KEEP_LABEL = "⏭ بدون تغییر"
EDIT_KEEP_TOKENS = frozenset({"", "-", "—", "–", EDIT_KEEP_LABEL, "بدون تغییر", "⏭"})


def edit_fields(row: Mapping[str, Any] | None = None) -> list[str]:
    """Editable fields, in prompt order.

    The id is asked only when the record does not have one yet, so it can be filled in.
    """
    fields = [c for c in INVENTORY_COLUMNS if c != "id"]
    if row is not None and not _cell_str((row or {}).get("id")):
        if "category_code" in fields:
            fields.insert(fields.index("category_code") + 1, "id")
        else:
            fields.insert(0, "id")
    return fields


def is_keep_answer(raw: object) -> bool:
    """Empty answer → keep the previous value."""
    text = "" if raw is None else " ".join(str(raw).split())
    return text in EDIT_KEEP_TOKENS


def current_value_fa(row: Mapping[str, Any] | None, field: str) -> str:
    val = (row or {}).get(field)
    return "—" if _is_blank(val) else _audit_val(val)


def edit_prompt_fa(field: str, row: Mapping[str, Any] | None, index: int, total: int) -> str:
    """«(۳/۲۰) کلید واژه — مقدار فعلی: نسوز …» (same wording in bot and web)."""
    label = FIELD_LABELS_FA.get(field, field)
    return (
        f"({index}/{total}) «{label}»{FIELD_HINTS_FA.get(field, '')}\n"
        f"مقدار فعلی: {current_value_fa(row, field)}\n"
        f"مقدار جدید را بفرستید؛ برای نگه داشتن مقدار قبلی «{EDIT_KEEP_LABEL}» را بزنید (یا «-» بفرستید)."
    )


def collect_edit_updates(row: Mapping[str, Any] | None, answers: Mapping[str, Any]) -> dict[str, str]:
    """Answers → updates: empty answers keep the previous value; unchanged values are dropped."""
    out: dict[str, str] = {}
    for field in edit_fields(row):
        if field not in answers or is_keep_answer(answers.get(field)):
            continue
        new = str(answers.get(field)).strip()
        if _audit_val(new) == _audit_val((row or {}).get(field)):
            continue
        out[field] = new
    return out


def list_ids_preview(df: pd.DataFrame | None, *, limit: int = 30) -> list[str]:
    """Short preview lines «id — product_name» for pick lists."""
    if df is None or df.empty:
        return []
    lines: list[str] = []
    for _, row in df.head(limit).iterrows():
        iid = _cell_str(row.get("id")) or "—"
        name = _cell_str(row.get("product_name"))
        loc = _cell_str(row.get("usage_location"))
        extra = f" [{loc}]" if loc else ""
        lines.append(f"{iid} — {name}{extra}" if name else f"{iid}{extra}")
    return lines


# ------------------------------------------------------------------ stock update (1405/07/25)
# «📥 به‌روزرسانی موجودی انبار»: the warehouse export has only code / id+name / stock.
# It must never damage منبع اصلی: existing ids get ONLY the new stock (name only if blank);
# every other column is kept. New ids (already filtered by ``filter_inventory_upload``:
# known 4-digit code, never 1800) are appended with what the file has — rates etc. stay
# empty and are listed so an authorized user can fill them. A valid stock file that
# omits a unique usable id keeps that row and sets only «موجودی» to 0 (v1.7.25).
# Placeholder ids («xxxxxxxxxxxxx», codes 1730/1731/1732) and any id that is not
# unique in منبع اصلی are not keys: their quantity is left as-is. An empty or
# unusable snapshot (no usable id with a numeric quantity) does not zero anything.
# Contractor and company rows share this one «موجودی» column; site stock is untouched.
SOURCE_RATE_COLS: tuple[str, ...] = (
    "billet_renovation", "billet_patching", "bloom_renovation", "bloom_patching",
    "slab_renovation", "slab_patching",
)


def _blank(value: object) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    return not str(value).strip()


def _has_numeric_qty(value: object) -> bool:
    """True for a real stock number, including zero. Blank / non-numeric → False."""
    if _blank(value):
        return False
    num = pd.to_numeric(value, errors="coerce")
    try:
        return not bool(pd.isna(num))
    except (TypeError, ValueError):
        return False


def _stock_snapshot_applicable(new: pd.DataFrame | None) -> bool:
    """True when ``new`` is a warehouse snapshot that may zero absent source rows.

    An empty frame, a frame with no «موجودی» column, or a frame whose rows have no
    usable material id with a numeric quantity (placeholder-only, all rejected, all
    blank stock) must not zero the live منبع اصلی.
    """
    if new is None or getattr(new, "empty", True):
        return False
    if "id" not in new.columns or "quantity" not in new.columns:
        return False
    from excel.id_parse import is_usable_material_id

    for _, row in new.iterrows():
        if is_usable_material_id(row.get("id")) and _has_numeric_qty(row.get("quantity")):
            return True
    return False


def merge_stock_update(
    old: pd.DataFrame | None, new: pd.DataFrame | None
) -> tuple[pd.DataFrame, dict[str, Any]]:
    info: dict[str, Any] = {"updated": 0, "added": [], "missing_kept": 0, "zeroed": 0}
    if new is None or getattr(new, "empty", True):
        info["zero_skipped"] = "empty"
        return (old.copy() if old is not None else pd.DataFrame()), info
    if old is None or getattr(old, "empty", True):
        return new.copy(), info
    if not _stock_snapshot_applicable(new):
        info["zero_skipped"] = "no_applicable_rows"
        return old.copy(), info
    out = old.copy()
    for col in new.columns:
        if col not in out.columns:
            out[col] = None
    out = out.astype({c: object for c in out.columns})
    from excel.id_parse import is_usable_material_id

    # v1.7.21: a stock file never matches by a placeholder (no digits) or by an id
    # that is not unique in منبع اصلی (several items may share «xxxxxxxxxxxxx»).
    counts: dict[str, int] = {}
    for v in out["id"]:
        k = _norm_id(v)
        if k:
            counts[k] = counts.get(k, 0) + 1
    pos = {_norm_id(v): i for i, v in zip(out.index, out["id"])
           if is_usable_material_id(v) and counts.get(_norm_id(v), 0) == 1}
    seen: set[str] = set()
    added_rows: list[dict[str, Any]] = []
    for _, row in new.iterrows():
        iid = _norm_id(row.get("id"))
        if not iid or not is_usable_material_id(row.get("id")) or counts.get(iid, 0) > 1:
            continue
        seen.add(iid)
        if iid in pos:
            i = pos[iid]
            out.at[i, "quantity"] = row.get("quantity")
            # v1.7.20: a stock upload changes ONLY «موجودی». Blank descriptive cells that the
            # file could fill are proposed to owner/manager instead (never written here).
            for col in ("product_name", "category_code", "unit"):
                if col in out.columns and col in new.columns and _blank(out.at[i, col]) \
                        and not _blank(row.get(col)):
                    val = _norm_code4(row.get(col)) if col == "category_code" else _cell_str(row.get(col))
                    info.setdefault("proposed_fills", []).append(
                        {"id": _cell_str(out.at[i, "id"]), "col": col, "old": "", "new": val})
            info["updated"] += 1
        else:
            rec = {c: (row.get(c) if c in new.columns else None) for c in out.columns}
            pre, diff = sibling_defaults(old, row.get("category_code"))
            for col, val in pre.items():
                if _blank(rec.get(col)):
                    rec[col] = val
            added_rows.append(rec)
            info["added"].append({
                "id": _cell_str(row.get("id")),
                "category_code": _norm_code4(row.get("category_code")),
                "product_name": _cell_str(row.get("product_name")),
                "prefilled": sorted(pre),
                "differing": diff,
            })
    # Unique usable ids absent from this snapshot: row stays, only «موجودی» becomes 0.
    # Placeholder / non-unique ids are not in ``pos`` and are not touched.
    zeroed = 0
    for k, i in pos.items():
        if k in seen:
            continue
        out.at[i, "quantity"] = 0
        zeroed += 1
    info["zeroed"] = zeroed
    info["missing_kept"] = zeroed
    if added_rows:
        out = pd.concat([out, pd.DataFrame(added_rows, columns=out.columns)], ignore_index=True)
    info["missing"] = [
        {
            "کد ۴ رقمی": _norm_code4(old.at[i, "category_code"]) if "category_code" in old.columns else "",
            "آیدی": _cell_str(old.at[i, "id"]),
            "شرح": _cell_str(old.at[i, "product_name"]) if "product_name" in old.columns else "",
            "موجودی قبلی": old.at[i, "quantity"] if "quantity" in old.columns else None,
            "واحد": _cell_str(old.at[i, "unit"]) if "unit" in old.columns else "",
        }
        for k, i in pos.items() if k not in seen
    ]
    return out.reset_index(drop=True), info


ALL_RATE_COLS: tuple[str, ...] = (*SOURCE_RATE_COLS, "casting_floor")


def _rate_num(value: object) -> float | None:
    v = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(v) or float(v) == 0:
        return None
    return float(v)


def _any_rate(df: pd.DataFrame | None) -> bool:
    if df is None or df.empty:
        return False
    cols = [c for c in ALL_RATE_COLS if c in df.columns]
    if not cols:
        return False
    vals = df[cols].apply(pd.to_numeric, errors="coerce").fillna(0)
    return bool((vals != 0).any().any())


def rates_wiped(old: pd.DataFrame | None, merged: pd.DataFrame | None) -> bool:
    """True when old had any consumption rate (7 cols incl. سطح ریخته گری) and merged has none."""
    if not _any_rate(old):
        return False
    return not _any_rate(merged)


def rate_losses(old: pd.DataFrame | None, merged: pd.DataFrame | None) -> list[dict[str, Any]]:
    """Partial wipe: (id, col) cells that had a rate in old and are blank/0 in merged."""
    if old is None or old.empty or merged is None or merged.empty or "id" not in old.columns \
            or "id" not in merged.columns:
        return []
    cols = [c for c in ALL_RATE_COLS if c in old.columns]
    if not cols:
        return []
    m_idx = {}
    for i, rid in enumerate(merged["id"].map(_norm_id)):
        m_idx.setdefault(rid, i)
    out: list[dict[str, Any]] = []
    for _, row in old.iterrows():
        rid = _norm_id(row.get("id"))
        if not rid or rid not in m_idx:
            continue
        mrow = merged.iloc[m_idx[rid]]
        for c in cols:
            ov = _rate_num(row.get(c))
            if ov is None:
                continue
            if c not in merged.columns or _rate_num(mrow.get(c)) is None:
                out.append({"id": rid, "col": c, "old": ov,
                            "name": _cell_str(row.get("product_name"))})
    return out


def rate_loss_note_fa(losses: list[dict[str, Any]], *, limit: int = 12) -> str:
    from services.units import fmt_num

    lines = [
        f"⛔ ذخیره انجام نشد: با این فایل {len(losses)} خانهٔ نرخ مصرف که مقدار داشت خالی می‌شد "
        "(پاک شدن بخشی از نرخ‌ها). منبع اصلی بدون تغییر ماند.",
    ]
    for x in losses[:limit]:
        lines.append(f"• {x['id']} — {FIELD_LABELS_FA.get(x['col'], x['col'])}: {fmt_num(x['old'])} ← خالی")
    if len(losses) > limit:
        lines.append(f"… و {len(losses) - limit} خانهٔ دیگر")
    lines.append("اگر عمداً است، «⚠️ تأیید پاک شدن نرخ‌ها» را بزنید و فایل را دوباره بفرستید "
                 "(در وب: گزینهٔ «پاک شدن نرخ‌ها را تأیید می‌کنم»).")
    return "\n".join(lines)


NO_RATES_FA = (
    "\n⚠️ هشدار: منبع اصلی ذخیره‌شده هیچ نرخ مصرفی ندارد (ستون‌های نوسازی/پچینگ اسلب، بلوم، بیلت "
    "و سطح ریخته گری خالی یا ناموجودند). گزارش‌های «N تاندیش» و «اقلام بحرانی» بدون نرخ خالی می‌مانند. "
    "نرخ‌ها را با «📥 ورود نرخ‌های مصرف» وارد کنید."
)


def no_rates_warning_fa(df: pd.DataFrame | None) -> str:
    if df is None or df.empty:
        return ""
    return "" if _any_rate(df) else NO_RATES_FA


def added_without_rates(df: pd.DataFrame | None, added: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if df is None or df.empty or not added or "id" not in df.columns:
        return []
    ids = {_norm_id(a.get("id")): a for a in added}
    out = []
    for _, row in df.iterrows():
        rid = _norm_id(row.get("id"))
        if rid in ids and not _any_rate(pd.DataFrame([row])):
            out.append(ids[rid])
    return out


def added_without_rates_note_fa(items: list[dict[str, Any]], *, limit: int = 15) -> str:
    if not items:
        return ""
    lines = [f"\n⚠️ {len(items)} شناسهٔ جدید بدون نرخ مصرف (در گزارش‌های نیاز صفر حساب می‌شوند):"]
    for a in items[:limit]:
        lines.append(f"• {a.get('id')} ({a.get('category_code')}) {a.get('product_name') or ''}".rstrip())
    if len(items) > limit:
        lines.append(f"… و {len(items) - limit} مورد دیگر")
    return "\n".join(lines)


RATES_WIPED_FA = (
    "⛔ ذخیره انجام نشد: با این فایل، نرخ‌های مصرف منبع اصلی (نوسازی/پچینگ اسلب، بلوم، بیلت، سطح ریخته گری) "
    "همگی خالی می‌شدند. منبع اصلی بدون تغییر ماند. فایل را بررسی کنید یا با مدیر سیستم تماس بگیرید."
)


def stock_update_note_fa(info: dict[str, Any], *, limit: int = 15) -> str:
    lines = [
        f"\nبه‌روزرسانی موجودی: موجودی {info.get('updated', 0)} شناسه به‌روز شد؛ "
        "سایر ستون‌های منبع اصلی (نرخ‌ها، واحد، نقطه بحرانی، اولویت، …) دست نخورد."
    ]
    if info.get("zeroed"):
        lines.append(
            f"{info['zeroed']} شناسهٔ منبع اصلی در این فایل نبود؛ فقط موجودی‌شان صفر شد "
            "(ردیف حذف نشد و بقیهٔ ستون‌ها ماند)."
        )
    added = info.get("added") or []
    if added:
        lines.append(
            f"➕ {len(added)} شناسهٔ جدید (با کد ۴ رقمی موجود) اضافه شد. ستون‌هایی که در همهٔ "
            "ردیف‌های همان کد یکسان بود کپی شد؛ ستون‌های متفاوت خالی ماند. تأمین‌کننده از شناسه "
            "تعیین شد. لطفاً اطلاعات این رکوردها را تکمیل کنید («اولویت» پیش‌فرض ۱): «📦 منبع اصلی ← 🆕 تکمیل رکوردهای جدید» "
            "(وب: تنظیمات ← منبع اصلی ← 🆕 تکمیل رکوردهای جدید):"
        )
        for a in added[:limit]:
            lab = lambda cols: "، ".join(FIELD_LABELS_FA.get(c, c) for c in cols)  # noqa: E731
            line = f"• {a['id']} ({a['category_code']}) {a['product_name']}"
            if a.get("differing"):
                line += f"\n   خالی (متفاوت بین هم‌کدها): {lab(a['differing'])}"
            if a.get("prefilled"):
                line += f"\n   کپی‌شده: {lab(a['prefilled'])}"
            lines.append(line)
        if len(added) > limit:
            lines.append(f"… و {len(added) - limit} مورد دیگر")
    return "\n".join(lines)


# ---- sibling prefill for new ids (1405/07/25) ----
NO_PREFILL_COLS = frozenset({"id", "product_name", "quantity", "priority", "contractor_or_company", "category_code"})


def sibling_defaults(
    df: pd.DataFrame | None,
    code: object,
    *,
    skip: frozenset[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Values shared by ALL منبع اصلی rows of a 4-digit code → (prefill, differing cols).

    A column is prefilled only when every sibling row has the same non-blank value.
    If siblings disagree (blank vs filled counts as disagreement) the column is listed
    in ``differing``; all-blank columns are neither prefilled nor listed.
    """
    c4 = _norm_code4(code)
    if df is None or df.empty or not c4 or "category_code" not in df.columns:
        return {}, []
    sib = df[df["category_code"].map(_norm_code4) == c4]
    if sib.empty:
        return {}, []
    excluded = NO_PREFILL_COLS if skip is None else skip
    values: dict[str, Any] = {}
    differing: list[str] = []
    for col in INVENTORY_COLUMNS:
        if col in excluded or col not in sib.columns:
            continue
        cells = ["" if _blank(v) else _cell_str(v) for v in sib[col]]
        uniq = set(cells)
        if uniq == {""}:
            continue
        if len(uniq) == 1:
            values[col] = sib[col].iloc[0]
        else:
            differing.append(col)
    return values, differing


# Columns a brand-new id keeps from the uploaded file. Everything else is
# taken from the rows that already share its 4-digit code.
NEW_ID_FROM_FILE = frozenset({"id", "category_code", "product_name", "quantity", "contractor_or_company"})


def fill_new_ids_from_same_code(
    old: pd.DataFrame | None,
    new: pd.DataFrame | None,
) -> tuple[pd.DataFrame | None, list[dict[str, Any]]]:
    """New ids keep code, id, description and quantity from the file.

    Every other column that is blank in the file is filled with the value shared by
    the previous source's rows of that same 4-digit code (v1.7.20: a non-blank value
    written in the file is kept). If that code did not exist yet,
    the other rows of the new file are used. An id that was already in the
    source is left exactly as the new file wrote it.
    """
    if new is None or getattr(new, "empty", True):
        return new, []
    out = new.copy().astype({c: object for c in new.columns})
    old_ids: set[str] = set()
    if old is not None and not getattr(old, "empty", True) and "id" in old.columns:
        old_ids = {_norm_id(v) for v in old["id"]} - {""}
    notes: list[dict[str, Any]] = []
    for i, row in out.iterrows():
        iid = _norm_id(row.get("id"))
        if not iid or iid in old_ids:
            continue
        code = row.get("category_code")
        pre, diff = sibling_defaults(old, code, skip=NEW_ID_FROM_FILE)
        if not pre and not diff:
            others = out.drop(index=i)
            pre, diff = sibling_defaults(others, code, skip=NEW_ID_FROM_FILE)
        applied: list[str] = []
        for col, val in pre.items():
            if col not in out.columns:
                out[col] = None
            # v1.7.20: a value the owner wrote in the file wins (e.g. «ماهیت کالا»,
            # «شماره دستور کار»); same-code values only fill the file's blank cells.
            if not _blank(out.at[i, col]):
                continue
            out.at[i, col] = val
            applied.append(col)
        notes.append({
            "id": _cell_str(row.get("id")),
            "category_code": _norm_code4(code),
            "product_name": _cell_str(row.get("product_name")),
            "prefilled": applied,
            "differing": [c for c in diff if c not in NEW_ID_FROM_FILE],
        })
    return out.reset_index(drop=True), notes


def new_id_sibling_note_fa(notes: list[dict[str, Any]], *, limit: int = 15) -> str:
    if not notes:
        return ""
    lines = [
        f"\nردیف‌های جدید: کد چهاررقمی، شناسه، شرح و موجودی از فایل است. "
        f"بقیهٔ ستون‌ها از همان کد چهاررقمی گذاشته شد ({len(notes)} ردیف)."
    ]
    for note in notes[:limit]:
        lab = "، ".join(FIELD_LABELS_FA.get(c, c) for c in note.get("prefilled") or [])
        line = f"• {note['id']} (کد {note['category_code'] or '—'}) {note.get('product_name') or ''}".rstrip()
        if lab:
            line += f"\n   از هم‌کد: {lab}"
        differing = note.get("differing") or []
        if differing:
            dlab = "، ".join(FIELD_LABELS_FA.get(c, c) for c in differing)
            line += f"\n   هم‌کدها یکی نبودند، از فایل ماند: {dlab}"
        lines.append(line)
    if len(notes) > limit:
        lines.append(f"… و {len(notes) - limit} ردیف دیگر")
    return "\n".join(lines)


# ------------------------------------------------------------------ v1.7.20 approval appliers
# Every منبع اصلی change other than the «موجودی» column of an input-file upload goes
# through services.main_source_approvals; these functions apply an approved request.
def _json_safe(value: object) -> object:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:  # noqa: BLE001
            pass
    return value


def record_from_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """JSON-safe dict of one inventory row (all INVENTORY_COLUMNS)."""
    return {c: _json_safe(row.get(c)) for c in INVENTORY_COLUMNS}


def add_rows_bulk(db: Database, rows: list[Mapping[str, Any]], *, bale_user_id: str | int) -> dict[str, Any]:
    """Append rows whose id is not yet in منبع اصلی (one persist). Existing ids are skipped."""
    df = load_primary_frame(db, bale_user_id=bale_user_id)
    if df is None:
        df = ensure_inventory_columns(pd.DataFrame())
    have = {_norm_id(v) for v in df.get("id", [])} - {""}
    new_rows: list[dict[str, Any]] = []
    skipped = 0
    for rec in rows:
        iid = _norm_id(rec.get("id"))
        if not iid or iid in have:
            skipped += 1
            continue
        have.add(iid)
        row = {c: rec.get(c) for c in INVENTORY_COLUMNS}
        row["category_code"] = _norm_code4(row.get("category_code"))
        if _blank(row.get("priority")):
            row["priority"] = 1
        new_rows.append(row)
    if new_rows:
        df = pd.concat([df.astype(object), pd.DataFrame(new_rows, columns=INVENTORY_COLUMNS)], ignore_index=True)
        persist_primary_frame(db, ensure_inventory_columns(df), bale_user_id=bale_user_id)
    return {"added": len(new_rows), "skipped": skipped, "added_rows": new_rows}


def apply_field_updates(db: Database, updates: list[Mapping[str, Any]], *, bale_user_id: str | int) -> dict[str, Any]:
    """Write approved cell changes [{id, col, new}] (re-located by id; one persist)."""
    df = load_primary_frame(db, bale_user_id=bale_user_id)
    if df is None or df.empty:
        raise ValueError("منبع اصلی هنوز آپلود نشده است.")
    df = df.astype(object)
    pos = {}
    for i, v in zip(df.index, df["id"]):
        pos.setdefault(_norm_id(v), i)
    written = missing = 0
    for u in updates:
        col = str(u.get("col") or "")
        idx = pos.get(_norm_id(u.get("id")))
        if idx is None or col not in INVENTORY_COLUMNS or col == "id":
            missing += 1
            continue
        val = u.get("new")
        if col == "category_code":
            val = _norm_code4(val)
        elif col == "quantity":
            val = pd.to_numeric(pd.Series([val]), errors="coerce").iloc[0]
        df.at[idx, col] = val
        written += 1
    if written:
        persist_primary_frame(db, df, bale_user_id=bale_user_id)
    return {"written": written, "missing": missing}


def staging_dir() -> Path:
    d = UPLOAD_DIR / "main_source_staging"
    d.mkdir(parents=True, exist_ok=True)
    return d


def apply_staged_full_replace(db: Database, record: Mapping[str, Any], *, bale_user_id: str | int) -> dict[str, Any]:
    """Approved «جایگزینی کامل منبع اصلی» from a non-approver: persist the staged clean file."""
    path = Path(str(record.get("clean_path") or ""))
    if not path.is_file():
        raise FileNotFoundError("فایل آمادهٔ این درخواست پیدا نشد؛ دوباره آپلود شود.")
    df = pd.read_excel(path, engine="openpyxl")
    if df is None or df.empty:
        raise ValueError("فایل درخواست ردیفی ندارد.")
    new_codes = register_new_category_codes(db, df)
    persist_primary_frame(db, df, bale_user_id=bale_user_id, raw_path=record.get("raw_path") or None)
    return {"rows": int(len(df)), "new_codes": new_codes}


def register_new_category_codes(db: Database, df: pd.DataFrame | None) -> list[str]:
    """Authorized full-source replacement: 4-digit codes of the file that are not yet in the
    category-code list are registered (else their rows would be invisible in reports)."""
    if df is None or df.empty or "category_code" not in df.columns:
        return []
    known = known_category_codes(db)
    if known is None:
        return []
    added: list[str] = []
    for code in sorted({_norm_code4(v) for v in df["category_code"]} - {""}):
        if code in known or not (code.isdigit() and len(code) == 4):
            continue
        try:
            db.add_category_code(code)
            added.append(code)
        except Exception:  # noqa: BLE001
            logger.warning("could not register category code %s", code)
    return added


def known_category_codes(db: Database) -> set[str] | None:
    """Every registered 4-digit code (active or deliberately deactivated)."""
    try:
        return {str(r.get("code")) for r in db.list_category_codes(active_only=False)}
    except Exception:  # noqa: BLE001
        return None


def file_category_codes(path: Path | str) -> set[str]:
    """4-digit codes present in a منبع اصلی workbook (for the full-source allowlist)."""
    try:
        from excel.processor import load_excel

        raw = load_excel(Path(path), strict_tundish=False)
        raw = _normalize_columns(raw)
    except Exception:  # noqa: BLE001
        return set()
    if "category_code" not in raw.columns:
        return set()
    return {c for c in (_norm_code4(v) for v in raw["category_code"]) if c.isdigit() and len(c) == 4}


def is_surplus_change(updates: Mapping[str, Any], current: Mapping[str, Any] | None = None) -> bool:
    """True when an edit would turn a record into کد 1800 (مازاد)."""
    code = _norm_code4(updates.get("category_code")) if "category_code" in updates else ""
    if code == SURPLUS_CATEGORY_CODE:
        return _norm_code4((current or {}).get("category_code")) != SURPLUS_CATEGORY_CODE
    return False


def apply_segment_rule_to_ids(df: pd.DataFrame, ids: list[str]) -> pd.DataFrame:
    """Apply the id → پیمانکار/شرکت rule only to the given (newly added) ids."""
    from excel.id_parse import contractor_or_company_for_id

    if df is None or df.empty or not ids or "id" not in df.columns:
        return df
    want = {_norm_id(i) for i in ids}
    out = df.copy()
    if "contractor_or_company" not in out.columns:
        out["contractor_or_company"] = ""
    out["contractor_or_company"] = out["contractor_or_company"].astype(object)
    for idx, v in zip(out.index, out["id"]):
        if _norm_id(v) in want:
            lab = contractor_or_company_for_id(v)
            if lab:
                out.at[idx, "contractor_or_company"] = lab
    return out


def rows_for_approval(old: pd.DataFrame | None, new: pd.DataFrame | None,
                      skipped: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Full records (sibling prefill + id rule) of stock-file rows that need approval."""
    from excel.id_parse import contractor_or_company_for_id

    if new is None or new.empty or not skipped:
        return []
    want = {_norm_id(r.get("id")) for r in skipped} - {""}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _, row in new.iterrows():
        iid = _norm_id(row.get("id"))
        if iid not in want or iid in seen:
            continue
        seen.add(iid)
        rec = {c: _json_safe(row.get(c)) if c in new.columns else None for c in INVENTORY_COLUMNS}
        pre, _diff = sibling_defaults(old, row.get("category_code"))
        for col, val in pre.items():
            if _blank(rec.get(col)):
                rec[col] = _json_safe(val)
        rec["category_code"] = _norm_code4(rec.get("category_code"))
        lab = contractor_or_company_for_id(rec.get("id"))
        if lab:
            rec["contractor_or_company"] = lab
        if _blank(rec.get("priority")):
            rec["priority"] = 1
        out.append(rec)
    return out


def propose_usage_from_monthly(
    db: Database,
    monthly_df: pd.DataFrame | None,
    *,
    bale_user_id: str | int,
) -> dict[str, Any]:
    """Same rules as ``sync_usage_from_monthly`` but NOTHING is written: returns the cell
    changes [{id, col='usage_location', old, new}] for an owner/manager approval request."""
    loc_map = build_usage_location_map(monthly_df)
    inv = load_primary_frame(db, bale_user_id=bale_user_id)
    if inv is None or inv.empty:
        return {"ok": False, "updates": [], "reason": "no_inventory"}
    new_inv = inv
    safe_map = usage_map_keeping_shroud_floors(inv, loc_map)
    if safe_map:
        new_inv, _n = apply_usage_locations(inv, safe_map, only_blank=False)
    new_inv, _shroud = force_shroud_usage_locations(new_inv)
    updates: list[dict[str, Any]] = []
    for (_, a), (_, b) in zip(inv.iterrows(), new_inv.iterrows()):
        before, after = _cell_str(a.get("usage_location")), _cell_str(b.get("usage_location"))
        if before != after and _cell_str(a.get("id")):
            updates.append({"id": _cell_str(a.get("id")), "col": "usage_location", "old": before, "new": after})
    return {"ok": True, "updates": updates, "mapped": len(loc_map)}
