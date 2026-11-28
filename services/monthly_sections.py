"""v1.7.20 — per-section «مصرف ماهیانه» (Refractory Monthly Reports) — bot + web share this.

The plant system exports one workbook per section: Slab (4-11), Bloom (4-12), Billet (4-13)
(Total = 4-14). Each has «Sheet1» (packed 17-row block per month in column A + header row
217), «مصرف» (dashboard A1:O40, months B20:M20, metric rows 21–39, HEAT/TUNDISH chart),
«بتون» and «ریز اطلاعات» (detail rows with «سفارش کار»).

* ``detect_section``: section from the dashboard header (page code 4-11/12/13/14 and the
  TUNDISH name) and from «سفارش کار» of «ریز اطلاعات». Mixed work orders → «total»
  (backward compatible with the old single Total upload).
* ``register_upload``: stores the month metrics per (year, month, section) — a re-upload of
  the same month/section replaces it — and keeps a stable copy of the file per section+year.
* ``dashboard``: the «مصرف» page for بیلت / بلوم / اسلب, or «مجموع بخش‌ها» computed from
  the three sections (quantities summed; every ratio recomputed from the sums — never an
  average of ratios). Missing section/months are listed in a Persian warning.
* ``section_tons``: PRODUCT (TON) per section and month → tonnage source for the main goal
  (precedence over «📝 آمار تولید», which stays as the fallback).
"""
from __future__ import annotations

import json
import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

logger = logging.getLogger(__name__)

SECTIONS: tuple[str, ...] = ("billet", "bloom", "slab")  # menu order: بیلت، بلوم، اسلب
TOTAL = "total"
ALL = "all"  # «مجموع بخش‌ها» (computed)
SECTION_FA = {"billet": "بیلت", "bloom": "بلوم", "slab": "اسلب", TOTAL: "Total (4-14)", ALL: "مجموع بخش‌ها"}
SECTION_EN = {"billet": "BILLET", "bloom": "BLOOM", "slab": "SLAB", TOTAL: "TOTAL", ALL: "TOTAL (SUM OF SECTIONS)"}
PAGE_CODE = {"slab": "4-11", "bloom": "4-12", "billet": "4-13", TOTAL: "4-14"}
CODE_TO_SECTION = {v: k for k, v in PAGE_CODE.items()}
CHOICES: tuple[tuple[str, str], ...] = (
    ("billet", "۱ بیلت"), ("bloom", "۲ بلوم"), ("slab", "۳ اسلب"), (ALL, "۴ مجموع بخش‌ها"),
)

# Sheet1 block offsets (one 17-row block per month) — same order as «مصرف» rows 21–39.
BLOCK_KEYS: tuple[str, ...] = (
    "tundish", "heat", "heat_per_tundish", "product",
    "coating", "coating_kg_ton", "coating_kg_tundish",
    "castable", "castable_kg_ton", "castable_kg_tundish",
    "brick", "brick_kg_ton",
    "special_brick", "special_kg_ton",
    "ave_life", "relining", "patching",
)
QTY_KEYS: tuple[str, ...] = ("tundish", "heat", "product", "coating", "castable", "brick", "special_brick",
                             "relining", "patching")
# Dashboard rows (plant English labels kept) → metric key (None = blank spacer row 36)
ROWS: tuple[tuple[str, str | None], ...] = (
    ("NO. TUNDISH", "tundish"), ("NO. HEAT", "heat"), ("HEAT/TUNDISH", "heat_per_tundish"),
    ("PRODUCT (TON)", "product"),
    ("COATING  (Kg)", "coating"), ("KG /TON", "coating_kg_ton"), ("KG/TUNDISH", "coating_kg_tundish"),
    ("CASTABLE(Kg)", "castable"), ("KG /TON", "castable_kg_ton"), ("KG/TUNDISH", "castable_kg_tundish"),
    ("BRICK ", "brick"), ("KG /TON", "brick_kg_ton"),
    ("SPECIAL BRICK", "special_brick"), ("KG /TON", "special_kg_ton"),
    ("TOTAL KG/TON", "total_kg_ton"), ("", None),
    ("AVE-LIFE ( HEAT)", "ave_life"), ("NO. RELINNING", "relining"), ("NO. PATCHING ", "patching"),
)
_LABEL_TO_KEY = {}
# Sheet1 header row (A=month label, B=page, C=name) columns D..R = plant «Ave.»
_HEADER_AVE_KEYS: tuple[str, ...] = (
    "heat", "tundish", "heat_per_tundish", "product", "coating", "coating_kg_ton", "coating_kg_tundish",
    "castable", "castable_kg_ton", "castable_kg_tundish", "brick", "brick_kg_ton", "special_brick",
    "special_kg_ton", "total_kg_ton",
)
for _lab, _key in ROWS:
    _LABEL_TO_KEY.setdefault(" ".join(_lab.upper().split()), _key)

_FA_MONTHS = {"فروردین": 1, "اردیبهشت": 2, "خرداد": 3, "تیر": 4, "مرداد": 5, "شهریور": 6,
              "مهر": 7, "آبان": 8, "آذر": 9, "دی": 10, "بهمن": 11, "اسفند": 12}
_PAGE_RE = re.compile(r"4\s*-+\s*1\s*([1-4])")


# ------------------------------------------------------------------ helpers
def _norm_fa(text: Any) -> str:
    return " ".join(str(text or "").replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ").split())


def _num(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        try:
            if pd.isna(v):
                return None
        except (TypeError, ValueError):
            pass
        return float(v)
    t = str(v).strip().replace(",", "").replace("٬", "")
    if t in {"", "-", "—"}:
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _jalali_year_now() -> int:
    try:
        from bot.jalali import tehran_now
        import jdatetime

        return int(jdatetime.date.fromgregorian(date=tehran_now().date()).year)
    except Exception:  # noqa: BLE001
        return 1405


# ------------------------------------------------------------------ detection + parsing
def _section_from_text(text: Any) -> str | None:
    t = _norm_fa(text).upper()
    if not t:
        return None
    m = _PAGE_RE.search(t)
    if m:
        return CODE_TO_SECTION.get(f"4-1{m.group(1)}")
    for key, needles in ((TOTAL, ("TOTAL",)), ("slab", ("SLAB", "اسلب")), ("bloom", ("BLOOM", "بلوم")),
                         ("billet", ("BILLET", "بیلت"))):
        if any(n in t for n in needles):
            return key
    return None


def _read_header(wb: Any) -> dict[str, Any]:
    """Dashboard header: page code / TUNDISH name / month-year label (cached values)."""
    out: dict[str, Any] = {"page": None, "name": None, "label": None}
    if "مصرف" in wb.sheetnames:
        ws = wb["مصرف"]
        for r in range(1, 6):
            for c in range(1, 16):
                v = ws.cell(row=r, column=c).value
                if v is None:
                    continue
                txt = str(v)
                if out["page"] is None and _PAGE_RE.search(txt):
                    out["page"] = txt.strip()
        f1 = ws["F1"].value
        if f1 is not None and not str(f1).startswith("="):
            out["name"] = str(f1).strip()
        f3 = ws["F3"].value
        if f3 is not None and not str(f3).startswith("="):
            out["label"] = str(f3).strip()
    sh = wb["Sheet1"] if "Sheet1" in wb.sheetnames else None
    if sh is not None:
        for r in range(max(1, sh.max_row - 40), sh.max_row + 1):
            a, b, c = (sh.cell(row=r, column=i).value for i in (1, 2, 3))
            if b is not None and _PAGE_RE.search(str(b)):
                out["page"] = out["page"] or str(b).strip()
                out["name"] = out["name"] or (str(c).strip() if c is not None else None)
                out["label"] = out["label"] or (str(a).strip() if a is not None else None)
                out["sheet1_header_row"] = r
                # D..R of that row = the plant's «Ave.» column (heat, tundish, …)
                ave = {}
                for col, key in zip(range(4, 19), _HEADER_AVE_KEYS):
                    n = _num(sh.cell(row=r, column=col).value)
                    if n is not None:
                        ave[key] = n
                out["plant_ave"] = ave
                break
    return out


def _detail_groups(path: Path) -> tuple[set[str], int | None, int | None]:
    """(work-order groups present, most common Jalali year, last month) from «ریز اطلاعات»."""
    from excel.work_order import group_for_work_order

    try:
        xl = pd.ExcelFile(path, engine="openpyxl")
        sheet = next((s for s in xl.sheet_names if "ریز اطلاعات" in _norm_fa(s)), None)
        if sheet is None:
            return set(), None, None
        df = xl.parse(sheet)
    except Exception:  # noqa: BLE001
        return set(), None, None
    cols = {_norm_fa(c): c for c in df.columns}
    wo = cols.get("سفارش کار")
    groups: set[str] = set()
    if wo is not None:
        for v in df[wo].dropna():
            g = group_for_work_order(v)
            if g in SECTIONS:
                groups.add(g)
    year = month = None
    dcol = cols.get("تاریخ")
    if dcol is not None:
        years = [int(str(int(v))[:4]) for v in df[dcol].dropna() if _num(v) and len(str(int(_num(v)))) == 8]
        if years:
            year = max(set(years), key=years.count)
    mcol = cols.get("ماه")
    if mcol is not None:
        ms = [int(v) for v in (_num(x) for x in df[mcol]) if v and 1 <= v <= 12]
        if ms:
            month = max(ms)
    return groups, year, month


def detect_section(path: Path | str) -> dict[str, Any]:
    """→ {section: 'billet'|'bloom'|'slab'|'total'|None, header, detail_groups, warning}."""
    from openpyxl import load_workbook

    path = Path(path)
    header: dict[str, Any] = {}
    try:
        wb = load_workbook(path, read_only=False, data_only=True)
        try:
            header = _read_header(wb)
        finally:
            wb.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("monthly header read failed: %s", exc)
    groups, year, last_month = _detail_groups(path)
    head_sec = _section_from_text(header.get("page")) or _section_from_text(header.get("name"))
    if len(groups) > 1:
        detail_sec = TOTAL
    elif len(groups) == 1:
        detail_sec = next(iter(groups))
    else:
        detail_sec = None
    warning = ""
    if detail_sec == TOTAL:
        section = TOTAL  # mixed work orders → Total (old behaviour)
        if head_sec and head_sec != TOTAL:
            warning = (f"سربرگ فایل «{SECTION_FA[head_sec]}» است ولی «ریز اطلاعات» چند سفارش کار دارد؛ "
                       "فایل «مجموع» (Total) فرض شد.")
    elif detail_sec:
        section = detail_sec
        if head_sec and head_sec not in (detail_sec, TOTAL):
            warning = (f"سربرگ فایل «{SECTION_FA[head_sec]}» با سفارش کار «ریز اطلاعات» "
                       f"({SECTION_FA[detail_sec]}) یکی نیست؛ بخش «{SECTION_FA[detail_sec]}» فرض شد.")
        elif head_sec == TOTAL:
            # a Total report of a period in which only one section consumed material
            section = TOTAL
    else:
        section = head_sec
    return {"section": section, "header": header, "detail_groups": sorted(groups), "year": year,
            "last_month": last_month, "warning": warning, "header_section": head_sec}


def _label_year_month(label: Any) -> tuple[int | None, int | None]:
    """«شهريور-05» → (1405, 6)."""
    t = _norm_fa(label)
    if not t:
        return None, None
    month = next((n for name, n in _FA_MONTHS.items() if name in t), None)
    m = re.search(r"(\d{2,4})\s*$", t.replace("-", " ").strip())
    year = None
    if m:
        y = int(m.group(1))
        year = y if y > 1000 else (1400 + y if y < 100 else None)
    return year, month


def parse_dashboard(path: Path | str) -> dict[str, Any] | None:
    """Month metrics {month: {key: value}} from «مصرف» (cached values) or Sheet1 blocks."""
    from openpyxl import load_workbook

    path = Path(path)
    try:
        wb = load_workbook(path, read_only=False, data_only=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("monthly dashboard open failed: %s", exc)
        return None
    try:
        header = _read_header(wb)
        months: dict[int, dict[str, float | None]] = {}
        source = ""
        if "مصرف" in wb.sheetnames:
            ws = wb["مصرف"]
            mrow = None
            for r in range(1, min(ws.max_row, 60) + 1):
                if _norm_fa(ws.cell(row=r, column=1).value).upper() == "MONTH":
                    mrow = r
                    break
            if mrow:
                month_cols = {}
                for c in range(2, 14):
                    n = _num(ws.cell(row=mrow, column=c).value)
                    if n and 1 <= n <= 12:
                        month_cols[c] = int(n)
                prev_key = None
                ratio_after = {"coating": ["coating_kg_ton", "coating_kg_tundish"],
                               "castable": ["castable_kg_ton", "castable_kg_tundish"],
                               "brick": ["brick_kg_ton"], "special_brick": ["special_kg_ton"]}
                pending_ratios: list[str] = []
                any_val = False
                for r in range(mrow + 1, mrow + 25):
                    lab = " ".join(_norm_fa(ws.cell(row=r, column=1).value).upper().split())
                    if not lab:
                        continue
                    key = None
                    if lab in ("KG /TON", "KG/TON", "KG/TUNDISH", "KG /TUNDISH") and pending_ratios:
                        key = pending_ratios.pop(0)
                    elif lab.startswith("NO. TUNDISH"):
                        key = "tundish"
                    elif lab.startswith("NO. HEAT"):
                        key = "heat"
                    elif lab.startswith("HEAT/TUNDISH"):
                        key = "heat_per_tundish"
                    elif lab.startswith("PRODUCT"):
                        key = "product"
                    elif lab.startswith("COATING"):
                        key = "coating"
                    elif lab.startswith("CASTABLE"):
                        key = "castable"
                    elif lab.startswith("SPECIAL BRICK"):
                        key = "special_brick"
                    elif lab.startswith("BRICK"):
                        key = "brick"
                    elif lab.startswith("TOTAL KG"):
                        key = "total_kg_ton"
                    elif lab.startswith("AVE-LIFE") or lab.startswith("AVE LIFE"):
                        key = "ave_life"
                    elif "RELIN" in lab:
                        key = "relining"
                    elif "PATCH" in lab:
                        key = "patching"
                    if key in ratio_after:
                        pending_ratios = list(ratio_after[key])
                    if not key:
                        continue
                    prev_key = key
                    for c, mo in month_cols.items():
                        v = ws.cell(row=r, column=c).value
                        if isinstance(v, str) and v.startswith("="):
                            continue  # no cached value
                        n = _num(v)
                        months.setdefault(mo, {})[key] = n
                        if n not in (None, 0.0) and key not in ("ave_life", "relining", "patching"):
                            any_val = True
                _ = prev_key
                if any_val:
                    source = "مصرف"
                else:
                    months = {}
        if not months and "Sheet1" in wb.sheetnames:
            sh = wb["Sheet1"]
            for mo in range(1, 13):
                base = 1 + 17 * (mo - 1)
                vals = {k: _num(sh.cell(row=base + i, column=1).value) for i, k in enumerate(BLOCK_KEYS)}
                vals["total_kg_ton"] = _num(sh.cell(row=218 + mo - 1, column=1).value)
                months[mo] = vals
            if any(v not in (None, 0.0) for m in months.values() for v in m.values()):
                source = "Sheet1"
            else:
                months = {}
        if not months:
            return None
        year, report_month = _label_year_month(header.get("label"))
        return {"months": months, "header": header, "year": year, "report_month": report_month, "source": source}
    finally:
        wb.close()


def _has_data(m: dict[str, Any] | None) -> bool:
    return bool(m) and any((m.get(k) or 0) > 0 for k in ("tundish", "heat", "product", "coating", "castable",
                                                          "brick", "special_brick"))


# ------------------------------------------------------------------ storage
def _ensure(db: Any) -> None:
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS monthly_section_metrics (
                year INTEGER NOT NULL,
                month INTEGER NOT NULL,
                section TEXT NOT NULL,
                metrics_json TEXT NOT NULL,
                file_path TEXT,
                extract_id INTEGER,
                uploaded_by TEXT,
                uploaded_at TEXT NOT NULL,
                PRIMARY KEY (year, month, section)
            );
            CREATE TABLE IF NOT EXISTS monthly_section_files (
                section TEXT NOT NULL,
                year INTEGER NOT NULL,
                file_path TEXT NOT NULL,
                extract_id INTEGER,
                report_month INTEGER,
                page_code TEXT,
                uploaded_by TEXT,
                uploaded_at TEXT NOT NULL,
                plant_ave_json TEXT,
                PRIMARY KEY (section, year)
            );
            """
        )
        cols = {r[1] for r in conn.execute("PRAGMA table_info(monthly_section_files)").fetchall()}
        if "plant_ave_json" not in cols:
            conn.execute("ALTER TABLE monthly_section_files ADD COLUMN plant_ave_json TEXT")


def _store_dir() -> Path:
    from config import UPLOAD_DIR

    d = Path(UPLOAD_DIR) / "monthly_sections"
    d.mkdir(parents=True, exist_ok=True)
    return d


def register_upload(db: Any, *, raw_path: Path, clean_path: Path | None = None, extract_id: int | None = None,
                    user: dict | None = None) -> dict[str, Any]:
    """Detect section, store month metrics (replace same month/section) + a stable file copy."""
    _ensure(db)
    det = detect_section(raw_path)
    section = det.get("section")
    parsed = parse_dashboard(raw_path)
    groups, d_year, d_month = det.get("detail_groups"), det.get("year"), det.get("last_month")
    year = d_year or (parsed or {}).get("year") or _jalali_year_now()
    if (parsed or {}).get("year") and d_year and parsed["year"] != d_year:
        det["warning"] = (det.get("warning") or "") + f" سال سربرگ ({parsed['year']}) با سال ریز اطلاعات ({d_year}) یکی نیست؛ {d_year} استفاده شد."
    result: dict[str, Any] = {"section": section, "year": year, "months": [], "warning": det.get("warning") or "",
                              "detail_groups": groups, "parsed": bool(parsed)}
    if section is None:
        result["note_fa"] = ("\nℹ بخش این فایل مصرف ماهیانه (بیلت/بلوم/اسلب) تشخیص داده نشد؛ "
                             "فقط «ریز اطلاعات» آن در خلاصهٔ مصرف استفاده می‌شود.")
        return result
    dest = _store_dir() / f"{section}_{year}.xlsx"
    try:
        shutil.copy2(raw_path, dest)
    except OSError:
        logger.exception("could not keep a copy of the monthly file")
        dest = Path(raw_path)
    report_month = (parsed or {}).get("report_month") or d_month
    stored: list[int] = []
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO monthly_section_files (section, year, file_path, extract_id, report_month, page_code,
                   uploaded_by, uploaded_at, plant_ave_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(section, year) DO UPDATE SET file_path=excluded.file_path, extract_id=excluded.extract_id,
                   report_month=excluded.report_month, page_code=excluded.page_code,
                   uploaded_by=excluded.uploaded_by, uploaded_at=excluded.uploaded_at,
                   plant_ave_json=excluded.plant_ave_json""",
            (section, int(year), str(dest), extract_id, report_month, (det.get("header") or {}).get("page"),
             str((user or {}).get("bale_user_id") or ""), _now(),
             json.dumps((det.get("header") or {}).get("plant_ave") or {}, ensure_ascii=False)),
        )
        if parsed:
            last = report_month or max((mo for mo, m in parsed["months"].items() if _has_data(m)), default=0)
            for mo, m in sorted(parsed["months"].items()):
                # months up to the report month are covered (a section may truly cast 0 t);
                # later months are stored only when they carry data.
                if not (mo <= (last or 0) or _has_data(m)):
                    continue
                conn.execute(
                    """INSERT INTO monthly_section_metrics (year, month, section, metrics_json, file_path, extract_id,
                           uploaded_by, uploaded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(year, month, section) DO UPDATE SET metrics_json=excluded.metrics_json,
                           file_path=excluded.file_path, extract_id=excluded.extract_id,
                           uploaded_by=excluded.uploaded_by, uploaded_at=excluded.uploaded_at""",
                    (int(year), int(mo), section, json.dumps(m, ensure_ascii=False), str(dest), extract_id,
                     str((user or {}).get("bale_user_id") or ""), _now()),
                )
                stored.append(int(mo))
    result["months"] = stored
    result["file_path"] = str(dest)
    if section in SECTIONS and stored:
        # PRODUCT (TON) is now the tonnage source → refresh the «هدف اصلی» month aggregates
        try:
            from services import main_goal_persist as mgp

            for mo in stored:
                mgp.sync_month_aggregate(db, f"m:{int(year):04d}-{int(mo):02d}", user=user or {},
                                         source="monthly_sections")
        except Exception:  # noqa: BLE001
            logger.exception("main-goal sync after monthly section upload failed")
    result["note_fa"] = upload_note_fa(db, result)
    return result


def upload_note_fa(db: Any, res: dict[str, Any]) -> str:
    sec = res.get("section")
    fa = SECTION_FA.get(sec, sec or "—")
    page = PAGE_CODE.get(sec or "", "")
    lines = [f"\n📊 بخش فایل مصرف ماهیانه: «{fa}»" + (f" ({page})" if page else "")
             + f" — سال {res.get('year')}"]
    if res.get("months"):
        ms = res["months"]
        lines.append(f"جدول «مصرف» ماه‌های {min(ms)} تا {max(ms)} ذخیره شد (آپلود دوبارهٔ همان بخش و ماه جایگزین می‌کند).")
    elif not res.get("parsed"):
        lines.append("شیت «مصرف» در این فایل خوانده نشد؛ فقط «ریز اطلاعات» استفاده می‌شود.")
    if res.get("warning"):
        lines.append("⚠ " + res["warning"].strip())
    if sec in SECTIONS:
        have = {s: bool(file_for(db, s, int(res.get("year") or 0))) for s in SECTIONS}
        lines.append("فایل بخش‌ها در این سال: " + " | ".join(
            f"{SECTION_FA[s]} {'✅' if have[s] else '⛔'}" for s in SECTIONS))
    return "\n".join(lines)


def file_for(db: Any, section: str, year: int | None = None) -> dict | None:
    _ensure(db)
    with db.connect() as conn:
        if year:
            r = conn.execute("SELECT * FROM monthly_section_files WHERE section=? AND year=?", (section, int(year))).fetchone()
        else:
            r = conn.execute("SELECT * FROM monthly_section_files WHERE section=? ORDER BY year DESC, uploaded_at DESC"
                             " LIMIT 1", (section,)).fetchone()
    if not r:
        return None
    d = dict(r)
    return d if Path(str(d.get("file_path") or "")).is_file() else None


def files_for(db: Any, section: str, years: Iterable[int] | None = None) -> list[Path]:
    _ensure(db)
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM monthly_section_files WHERE section=? ORDER BY year", (section,)).fetchall()]
    ys = set(years) if years else None
    return [Path(r["file_path"]) for r in rows
            if (ys is None or int(r["year"]) in ys) and Path(str(r["file_path"])).is_file()]


def metrics(db: Any, section: str) -> dict[tuple[int, int], dict[str, Any]]:
    _ensure(db)
    with db.connect() as conn:
        rows = conn.execute("SELECT year, month, metrics_json FROM monthly_section_metrics WHERE section=?",
                            (section,)).fetchall()
    return {(int(r[0]), int(r[1])): json.loads(r[2] or "{}") for r in rows}


def has_any(db: Any) -> bool:
    _ensure(db)
    with db.connect() as conn:
        return bool(conn.execute("SELECT 1 FROM monthly_section_files LIMIT 1").fetchone())


def has_month(db: Any, section: str, year: int, month: int) -> bool:
    """True when the section's monthly file already covers (year, month) — v1.7.22 alarm."""
    return (int(year), int(month)) in metrics(db, section)


# v1.7.22: the plant's «Total (4-14)» export (or any file that mixes sections) is no longer an
# upload option: «مجموع بخش‌ها» is computed from the three section files. Already stored Total
# data stays viewable (``dashboard`` falls back to it for months without section files).
REJECT_TOTAL_FA = (
    "⛔ این فایل «مجموع» (Total — صفحهٔ 4-14) یا ترکیبیِ چند بخش است و پذیرفته نشد؛ چیزی ذخیره نشد.\n"
    "از این پس فقط فایل جداگانهٔ هر بخش را بفرستید: بیلت (4-13)، بلوم (4-12) و اسلب (4-11) — "
    "«مجموع بخش‌ها» را ربات از روی همین سه فایل حساب می‌کند.\n"
    "راهنما: در «Refractory Monthly Reports» ستون TUNDISH را یک‌بار روی Billet، یک‌بار Bloom و یک‌بار Slab بگذارید."
)


def reject_reason_fa(path: Path | str) -> str | None:
    """Persian message when ``path`` is a Total (4-14) / mixed-section monthly file, else None."""
    try:
        det = detect_section(path)
    except Exception:  # noqa: BLE001
        return None
    if det.get("section") == TOTAL:
        extra = f"\n({det['warning']})" if det.get("warning") else ""
        return REJECT_TOTAL_FA + extra
    return None


# ------------------------------------------------------------------ math
def recompute(q: dict[str, Any]) -> dict[str, Any]:
    """Ratios from quantities (the plant formulas, verified on the 4-14 sample)."""
    def div(a: str | float, b: str) -> float | None:
        num = q.get(a) if isinstance(a, str) else a
        den = q.get(b)
        if num is None or not den:
            return None
        return round(float(num) / float(den), 3)

    out = dict(q)
    out["heat_per_tundish"] = div("heat", "tundish")
    out["coating_kg_ton"] = div("coating", "product")
    out["coating_kg_tundish"] = (round(float(q["coating"]) / float(q["tundish"])) if q.get("tundish") and q.get("coating") is not None else None)
    out["castable_kg_ton"] = div("castable", "product")
    out["castable_kg_tundish"] = (round(float(q["castable"]) / float(q["tundish"])) if q.get("tundish") and q.get("castable") is not None else None)
    out["brick_kg_ton"] = div("brick", "product")
    out["special_kg_ton"] = div("special_brick", "product")
    kg = sum(float(q.get(k) or 0) for k in ("coating", "castable", "brick", "special_brick"))
    out["total_kg_ton"] = round(kg / float(q["product"]), 3) if q.get("product") else None
    return out


def sum_sections(parts: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum quantities of several sections, then recompute every ratio from the sums.

    AVE-LIFE (HEAT) = relining-weighted mean of the sections' values (Σ life×relinings ÷ Σ relinings);
    «-» when no section reports relinings.
    """
    q: dict[str, Any] = {}
    for k in QTY_KEYS:
        vals = [_num(p.get(k)) for p in parts]
        q[k] = sum(v for v in vals if v is not None) if any(v is not None for v in vals) else None
    num = den = 0.0
    for p in parts:
        life, rel = _num(p.get("ave_life")), _num(p.get("relining"))
        if life and rel:
            num += life * rel
            den += rel
    out = recompute(q)
    out["ave_life"] = round(num / den, 1) if den else None
    return out


def _months_between(start: tuple[int, int], end: tuple[int, int]) -> list[tuple[int, int]]:
    y, m = start
    out = []
    while (y, m) <= end and len(out) < 240:
        out.append((y, m))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def dashboard(db: Any, choice: str, start: tuple[int, int] | None = None,
              end: tuple[int, int] | None = None) -> dict[str, Any] | None:
    """«مصرف» page data for one section or «مجموع بخش‌ها». None when nothing is stored."""
    _ensure(db)
    per = {s: metrics(db, s) for s in (*SECTIONS, TOTAL)}
    known = sorted({k for s in per.values() for k in s})
    if not known:
        return None
    if start is None or end is None:
        last_year = known[-1][0]
        start, end = (last_year, 1), (last_year, 12)
    months = _months_between(tuple(start), tuple(end))
    warnings: list[str] = []
    values: dict[tuple[int, int], dict[str, Any]] = {}
    source = ""
    if choice in SECTIONS:
        values = {ym: per[choice][ym] for ym in months if ym in per[choice]}
        source = f"فایل مصرف ماهیانهٔ {SECTION_FA[choice]} ({PAGE_CODE[choice]})"
        miss = [ym for ym in months if ym not in per[choice] and any(ym in per[s] for s in (*SECTIONS, TOTAL))]
        if miss:
            warnings.append(f"فایل «{SECTION_FA[choice]}» برای این ماه‌ها آپلود نشده: " + "، ".join(f"{y}/{m:02d}" for y, m in miss))
    else:
        section_months = [ym for ym in months if any(ym in per[s] for s in SECTIONS)]
        missing: dict[str, list[tuple[int, int]]] = {}
        for ym in months:
            have = [s for s in SECTIONS if ym in per[s]]
            if have:
                values[ym] = sum_sections([per[s][ym] for s in have])
                for s in SECTIONS:
                    if s not in have:
                        missing.setdefault(s, []).append(ym)
            elif ym in per[TOTAL]:
                values[ym] = recompute(dict(per[TOTAL][ym], **{}))
                values[ym]["ave_life"] = per[TOTAL][ym].get("ave_life")
                warnings.append(f"{ym[0]}/{ym[1]:02d}: فایل بخش‌ها نیست؛ از فایل Total (4-14) استفاده شد.")
        for s, yms in missing.items():
            warnings.append(f"⚠ فایل «{SECTION_FA[s]}» برای این ماه‌ها آپلود نشده و «مجموع» بدون آن است: "
                            + "، ".join(f"{y}/{m:02d}" for y, m in yms))
        source = "جمع سه فایل بیلت، بلوم و اسلب (نسبت‌ها از روی جمع‌ها دوباره حساب شده)" if section_months else "فایل Total (4-14)"
    if not values:
        return {"choice": choice, "title": SECTION_FA.get(choice, choice), "months": months, "rows": [], "empty": True,
                "warnings": warnings, "source": source}
    shown = [ym for ym in months if ym in values]
    multi_year = len({y for y, _ in shown}) > 1
    col_labels = [f"{y % 100:02d}/{m}" if multi_year else m for y, m in shown]
    # Ave / Total like the plant «مصرف» sheet (checked on the 4-14 sample):
    #   quantities → Total = Σ, Ave = mean of the non-zero months (AVERAGEIF >0);
    #   material KG/TON, KG/TUNDISH → Ave = mean of the non-zero monthly ratios;
    #   HEAT/TUNDISH and TOTAL KG/TON → Ave from the totals (Σheat/Σtundish, Σkg/Σton).
    tot_q = {k: sum(float(values[ym].get(k) or 0) for ym in shown) for k in QTY_KEYS}
    tot = recompute(tot_q)

    def _avg_nonzero(vals: list[Any], digits: int) -> float | None:
        nums = [float(v) for v in vals if _num(v)]
        return round(sum(nums) / len(nums), digits) if nums else 0.0

    plant_ave: dict[str, Any] = {}
    src_sec = choice if choice in SECTIONS else (TOTAL if not any(ym in per[s] for s in SECTIONS for ym in shown) else None)
    years_shown = {y for y, _ in shown}
    if src_sec and len(years_shown) == 1:
        y0 = next(iter(years_shown))
        stored = sorted(mo for (yy, mo), m in per[src_sec].items() if yy == y0 and _has_data(m))
        if stored and [mo for _y, mo in shown if _has_data(values[(y0, mo)])] == stored:
            meta = file_for(db, src_sec, y0) or {}
            try:
                plant_ave = json.loads(meta.get("plant_ave_json") or "{}")
            except (TypeError, ValueError):
                plant_ave = {}
    rows = []
    for label, key in ROWS:
        if key is None:
            rows.append({"label": "", "values": [None] * len(shown), "ave": None, "total": None, "key": None})
            continue
        vals = [values[ym].get(key) for ym in shown]
        if key in ("relining", "patching", "ave_life"):
            total, ave = None, None
        elif key in QTY_KEYS:
            total = tot_q.get(key)
            ave = round(_avg_nonzero(vals, 0) or 0)
        elif key in ("heat_per_tundish", "total_kg_ton"):
            total, ave = None, tot.get(key)
        else:
            digits = 0 if key.endswith("_kg_tundish") else 3
            total = None
            ave = _avg_nonzero(vals, digits)
            if digits == 0 and ave is not None:
                ave = int(round(ave))
        if key in plant_ave:  # the whole file is shown → keep the plant's own «Ave.» figure
            ave = plant_ave[key]
        rows.append({"label": label, "values": vals, "ave": ave, "total": total, "key": key})
    hpt = [values[ym].get("heat_per_tundish") for ym in shown]
    return {
        "choice": choice, "title": SECTION_FA.get(choice, choice), "title_en": SECTION_EN.get(choice, ""),
        "page": PAGE_CODE.get(choice, ""), "months": shown, "col_labels": col_labels, "rows": rows,
        "chart": {"x": list(range(1, len(shown) + 1)), "labels": col_labels, "y": [float(v or 0) for v in hpt]},
        "warnings": warnings, "source": source, "empty": False,
    }


def missing_warning_fa(dash: dict[str, Any] | None) -> str:
    if not dash or not dash.get("warnings"):
        return ""
    return "\n".join(dash["warnings"])


# ------------------------------------------------------------------ tonnage
def section_tons(db: Any) -> dict[tuple[int, int], dict[str, float]]:
    """{(year, month): {section: PRODUCT tons}} from per-section files (only real sections)."""
    out: dict[tuple[int, int], dict[str, float]] = {}
    try:
        for s in SECTIONS:
            for ym, m in metrics(db, s).items():
                v = _num(m.get("product"))
                if v is not None:
                    out.setdefault(ym, {})[s] = float(v)
    except Exception:  # noqa: BLE001
        logger.exception("section tons read failed")
    return out


def section_heats(db: Any) -> dict[tuple[int, int], dict[str, float]]:
    """{(year, month): {section: NO. HEAT}} from the per-section files (melts per section)."""
    out: dict[tuple[int, int], dict[str, float]] = {}
    try:
        for s in SECTIONS:
            for ym, m in metrics(db, s).items():
                v = _num(m.get("heat"))
                if v is not None:
                    out.setdefault(ym, {})[s] = float(v)
    except Exception:  # noqa: BLE001
        logger.exception("section heats read failed")
    return out


def overlay_production_row(row: dict | None, tons: dict[str, float] | None,
                           heats: dict[str, float] | None = None) -> dict | None:
    """Production row with per-section tonnage from the monthly files (precedence).

    v1.7.22: with all three sections present the month's melt count (``melt_count`` and the
    per-section ``*_melt_count``) is the Σ of «NO. HEAT» of the three files (this replaces the
    «تعداد کل ذوب‌ها» that used to be typed into «📝 آمار تولید»).
    """
    if not tons:
        return row
    out = dict(row or {})
    used = []
    for s in SECTIONS:
        if s in tons:
            out[f"{s}_tons"] = float(tons[s])
            used.append(s)
    out["total_tons"] = sum(float(out.get(f"{s}_tons") or 0) for s in SECTIONS)
    out["tonnage_source"] = "monthly_sections"
    out["tonnage_sections"] = used
    if heats:
        for s in SECTIONS:
            if s in heats:
                out[f"{s}_melt_count"] = float(heats[s])
        if all(s in heats for s in SECTIONS):
            out["melt_count"] = float(sum(heats[s] for s in SECTIONS))
            out["melts_source"] = "monthly_sections"
    return out


def synthesized_production_row(year: int, month: int, tons: dict[str, float],
                               heats: dict[str, float] | None = None) -> dict | None:
    """A production row for a month that has all three section files but no «📝 آمار تولید»."""
    if any(s not in tons for s in SECTIONS):
        return None
    try:
        from bot.jalali import format_month_year

        label = format_month_year(year, month, named=True)
    except Exception:  # noqa: BLE001
        label = f"{year}/{month:02d}"
    key = f"m:{int(year):04d}-{int(month):02d}"
    row = {
        "id": None, "period_key": key, "period_label": label, "year": int(year), "month": int(month),
        "sort_key": f"{int(year):04d}-{int(month):02d}", "melt_count": None, "source_type": "monthly_sections",
        "source_status": "valid", "report_tab": "monthly_sections", "notes_json": json.dumps(
            ["تناژ بخش‌ها از PRODUCT فایل‌های مصرف ماهیانه (4-11/4-12/4-13)"], ensure_ascii=False),
        "missing_json": "[]",
    }
    return overlay_production_row(row, tons, heats)


PRODUCTION_REMOVED_FA = (
    "ℹ️ ورود دستی «📝 آمار تولید» حذف شد.\n"
    "تناژ تولید هر بخش و تعداد ذوب‌ها اکنون از فایل مصرف ماهیانهٔ همان بخش خوانده می‌شود "
    "(ردیف PRODUCT و NO. HEAT). فایل ماهانهٔ بیلت (4-13)، بلوم (4-12) و اسلب (4-11) را از "
    "«📤 ورود فایل‌ها ← 📥 مصرف ماهیانه» بفرستید. آمار ثبت‌شدهٔ ماه‌های قبل همچنان نگه‌داری و خوانده می‌شود."
)
TONNAGE_NOTE_FA = "تناژ از فایل‌های مصرف ماهیانهٔ بخش‌ها (PRODUCT)"


# ---------- report menu (bot + web share these) ----------
CHOICE_ORDER = ("billet", "bloom", "slab", ALL)
CHOICE_LABEL_FA = {"billet": "۱ بیلت", "bloom": "۲ بلوم", "slab": "۳ اسلب", ALL: "۴ مجموع بخش‌ها"}
CHOICE_PROMPT_FA = (
    "خلاصه مصرف ماهیانه — کدام بخش؟\n"
    "۱ بیلت (4-13) | ۲ بلوم (4-12) | ۳ اسلب (4-11) | ۴ مجموع بخش‌ها\n"
    "خروجی شامل صفحهٔ «مصرف» (جدول + نمودار HEAT/TUNDISH) و خلاصهٔ مصرفی است."
)
_CHOICE_ALIASES = {
    "1": "billet", "۱": "billet", "بیلت": "billet", "billet": "billet",
    "2": "bloom", "۲": "bloom", "بلوم": "bloom", "bloom": "bloom",
    "3": "slab", "۳": "slab", "اسلب": "slab", "slab": "slab",
    "4": ALL, "۴": ALL, "مجموع": ALL, "مجموع بخش‌ها": ALL, "all": ALL, "total": ALL,
}


def parse_choice(text: Any) -> str | None:
    t = _norm_fa(text).strip().lower()
    if not t:
        return None
    for k, v in CHOICE_LABEL_FA.items():
        if t == _norm_fa(v).lower():
            return k
    if t in _CHOICE_ALIASES:
        return _CHOICE_ALIASES[t]
    first = t.split()[0]
    return _CHOICE_ALIASES.get(first)


def resolve_report(db: Any, choice: str, *, legacy_path: Path | None, legacy_label: str | None,
                   start: tuple[int, int] | None = None, end: tuple[int, int] | None = None) -> dict[str, Any]:
    """Which file(s) feed the monthly summary for ``choice`` + the «مصرف» dashboard.

    Returns {"sources": Path | list[Path] | None, "group", "label", "dashboard", "warnings"}.
    A section prefers its own uploaded file(s); otherwise the latest monthly file's rows of
    that section (by «سفارش کار»). «مجموع» = the three section files together, else the
    latest file (Total / mixed) unchanged — backward compatible.
    """
    choice = choice if choice in CHOICE_ORDER else ALL
    years = None
    if start and end:
        years = list(range(int(start[0]), int(end[0]) + 1))
    dash = None
    try:
        dash = dashboard(db, choice, start, end)
    except Exception:  # noqa: BLE001
        dash = None
    warnings = list((dash or {}).get("warnings") or [])
    if choice in SECTIONS:
        files = files_for(db, choice, years)
        if files:
            return {"sources": files if len(files) > 1 else files[0], "group": choice,
                    "label": f"فایل مصرف ماهیانهٔ {SECTION_FA[choice]} ({PAGE_CODE[choice]})",
                    "dashboard": dash, "warnings": warnings}
        if legacy_path is None:
            return {"sources": None, "group": choice, "label": None, "dashboard": dash, "warnings": warnings}
        warnings.append(f"فایل جداگانهٔ «{SECTION_FA[choice]}» ({PAGE_CODE[choice]}) آپلود نشده؛ "
                        f"ردیف‌های {SECTION_FA[choice]} از آخرین فایل مصرف ماهیانه (بر اساس «سفارش کار») جدا شد.")
        return {"sources": legacy_path, "group": choice,
                "label": f"{legacy_label or 'آخرین فایل مصرف ماهیانه'} — فقط {SECTION_FA[choice]}",
                "dashboard": dash, "warnings": warnings}
    files: list[Path] = []
    have: list[str] = []
    for s in SECTIONS:
        fs = files_for(db, s, years)
        if fs:
            files.extend(fs)
            have.append(s)
    if files:
        missing = [s for s in SECTIONS if s not in have]
        if missing and not any("آپلود نشده" in w for w in warnings):
            warnings.append("⚠ فایل این بخش‌ها آپلود نشده و «مجموع» بدون آن‌هاست: "
                            + "، ".join(SECTION_FA[s] for s in missing))
        return {"sources": files if len(files) > 1 else files[0], "group": None,
                "label": "مجموع فایل‌های مصرف ماهیانهٔ " + "، ".join(SECTION_FA[s] for s in have),
                "dashboard": dash, "warnings": warnings}
    return {"sources": legacy_path, "group": None, "label": legacy_label, "dashboard": dash, "warnings": warnings}
