"""v1.7.23 — اقلام بحرانی به «روش پایش انبار» (copied from the user's own app
``silent4time/system-payesh-anbar-nasoz-tandish`` v1.1.0, files ``app.js`` / ``page-ui.js``).

Exact formula of the payesh app (``needFigures`` in app.js):

    مصرف روزانه = (نرخ اسلب × تعداد تاندیش اسلب + نرخ بیلت × تعداد تاندیش بیلت
                   + نرخ بلوم × تعداد تاندیش بلوم) ÷ تعداد روزِ دورهٔ شمارش (پیش‌فرض ۳۰)
    موجودی       = ⌈موجودی شرکت آن کد چهاررقمی⌉   (ردیف‌های پیمانکار — شناسهٔ «xxxx0000…» — حساب نمی‌شوند)
    نیاز         = ⌈مصرف روزانه × دورهٔ نیاز − موجودی⌉   (دورهٔ نیاز: اقلام داخلی ۴۰ روز، خارجی ۱۸۰ روز)
    حد تحمل(روز) = ⌈موجودی ÷ مصرف روزانه⌉   (مصرف صفر → خالی)
    فقط اقلامی که نیاز خام آن‌ها > ۰ است در فهرست اقلام بحرانی می‌آیند.

Settings (all editable in the bot AND the web panel, stored in ``bot_settings``):
تعداد تاندیش هر بخش (from «📝 ثبت تعداد تاندیش» or the sequence-log average), تعداد روز
دورهٔ شمارش، دورهٔ نیاز اقلام داخلی/خارجی (روز یا ماه)، نرخ مصرف هر قلم برای اسلب/بیلت/بلوم،
نوع هر قلم (داخلی/خارجی)، اقلام غیرفعال.

The resulting sheets use the SAME template / draft → توضیحات → تأیید → بایگانی workflow as the
classic critical report (``services.critical_report_archive``), mode value ``"payesh"``.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

MODE = "payesh"
LABEL_FA = "روش پایش انبار"
SETTINGS_KEY = "payesh_critical_settings"

# [کد, شرح, واحد, نرخ اسلب, نرخ بیلت, نرخ بلوم, توضیح, نوع] — CATALOG of app.js v1.1.0, verbatim.
CATALOG: list[tuple] = [
    ("1207", "بتن 95 درصد آلومینا 0-6 ماله کشی", "Kg", None, 250, None, "طبق محاسبات مصرف 3 سال گذشته", "domestic"),
    ("1451", "بتن 80 گان", "Kg", None, 100, None, "100 کیلو به ازای هر تاندیش", "domestic"),
    ("1581", "شرود", "No", 1.3, None, None, "هر 3 تاندیش 4 شرود", "foreign"),
    ("1603", "سنگ درپوش بیلت D006", "No", None, 1, None, "هر تاندیش بیلت یک عدد", "domestic"),
    ("1605", "NSB", "No", 2, None, None, "هر تاندیش با نازل ثابت 2 عدد", "domestic"),
    ("1628", "توربو استاپ", "No", None, 1, None, "هر تاندیش بیلت یک عدد", "domestic"),
    ("1637", "صفحه محافظ دیواره بلومی", "No", None, None, 1, "هر تاندیش بلوم یک عدد", "domestic"),
    ("1638", "صفحه محافظ دیواره بیلتی", "No", None, 1, None, "هر تاندیش بیلت یک عدد", "domestic"),
    ("1640", "اسپینل کف / 760*700", "No", None, 0.012, 0.012, "برای 7 تاندیش بیلت و بلوم در سال", "domestic"),
    ("1643", "اسپینل کف / 660*660", "No", 0.005, 0.03, None, "میانگین سالانه اسلب و بیلت", "domestic"),
    ("1647", "اسپینل کف / 900*900", "No", None, None, None, "", "domestic"),
    ("1656", "جرم روکش 1200 دقیقه تاندیش بلوم و بیلت", "Kg", None, 1515, 1515, "1515 کیلوگرم برای هر تاندیش بلوم و بیلت", "domestic"),
    ("1661", "جرم 85 درصد آلومینا ریختنی درپوش تاندیش بیلت", "Kg", None, 200, None, "", "domestic"),
    ("1662", "بتن 86 درصد آلومینا مونولیتیک تاندیش", "Kg", None, 3000, None, "طبق محاسبات مصرف 3 سال گذشته", "domestic"),
    ("1668", "بتن اسپینل نوسازی بیلت", "Kg", None, 50, None, "میانگین 50 عدد برای هر تاندیش", "domestic"),
    ("1672", "استوپر", "No", 2, None, None, "هر تاندیش 2 عدد", "foreign"),
    ("1674", "نازل بیرونی سیستم تیوب چنجر تاندیش اسلب", "No", 4, None, None, "هر تاندیش 4 عدد", "foreign"),
    ("1676", "نازل داخلی سیستم تیوب چنجر تاندیش اسلب", "No", 2, None, None, "هر تاندیش 2 عدد", "foreign"),
    ("1678", "استارتر تیوب", "No", 2, None, None, "هر تاندیش 2 عدد", "domestic"),
    ("1710", "نازل 16.5", "No", None, 6, 6, "میانگین هر تاندیش بیلت و بلوم", "foreign"),
    ("1712", "نازل 17", "No", None, 6, 6, "میانگین هر تاندیش بیلت و بلوم", "foreign"),
    ("1714", "نازل 17.5", "No", None, 6, 6, "میانگین هر تاندیش بیلت و بلوم", "foreign"),
    ("1716", "نازل 18", "Kg", None, 6, 6, "میانگین هر تاندیش بیلت و بلوم", "foreign"),
    ("1717", "نازل 18.5", "Kg", None, 6, 6, "میانگین هر تاندیش بیلت و بلوم", "foreign"),
    ("1718", "نازل 19", "No", None, 6, 6, "میانگین هر تاندیش بیلت و بلوم", "foreign"),
    ("1730", "قیف پره دار 25 سانت", "No", None, 3, None, "میانگین هر تاندیش بیلت", "domestic"),
    ("1731", "قیف پره دار 30 سانت", "No", None, 3, None, "", "domestic"),
    ("1732", "قیف پره دار 35 سانت", "No", None, 3, None, "", "domestic"),
    ("1746", "بلنک پلیت اسلب", "No", 0.2, None, None, "میانگین مصرف ماهیانه 20 عدد", "domestic"),
]
CATALOG_BY_CODE = {row[0]: row for row in CATALOG}
SIDES = ("slab", "billet", "bloom")
SIDE_FA = {"slab": "اسلب", "billet": "بیلت", "bloom": "بلوم"}
SIDE_COL = {"slab": 3, "billet": 4, "bloom": 5}
TYPE_FA = {"domestic": "داخلی", "foreign": "خارجی"}
DEFAULT_REQUIREMENT_DAYS = {"domestic": 40, "foreign": 180}
DEFAULT_SPAN_DAYS = 30
DEFAULT_COUNTS = {"slab": 100, "billet": 70, "bloom": 0}  # index.html defaults of the payesh app
COUNTS_LATEST = "latest_manual"  # آخرین ثبت دستی «تعداد تاندیش» (مثل پایش: عدد ثبت‌شده می‌ماند)
COUNTS_LOG = "log_average"  # مبنای امروز گزارش کلاسیک (ثبت امروز یا میانگین لاگ توالی ۳ ماه)
COUNTS_MODE_FA = {COUNTS_LATEST: "آخرین ثبت دستی تعداد تاندیش", COUNTS_LOG: "ثبت امروز یا میانگین لاگ توالی تاندیش ۳ ماه کامل گذشته"}

COLUMNS = ["ردیف", "کد چهاررقمی", "کد و شرح کالا", "موجودی", "واحد", "نیاز", "حد تحمل(روز)"]
CONTRACTOR_COLUMNS = ["کد", "شرح", "ID", "موجودی"]
SETTINGS_COLUMNS = ["کد چهاررقمی", "کد و شرح کالا", "نوع", "دورهٔ نیاز (روز)", "نرخ اسلب", "نرخ بیلت",
                    "نرخ بلوم", "مصرف روزانه", "موجودی", "نیاز", "حد تحمل(روز)", "وضعیت", "توضیح"]

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫", "01234567890123456789.")
_FA = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa(v: Any) -> str:
    return str(v).translate(_FA)


def parse_number(value: Any) -> float | None:
    """Persian/Arabic digits + «٫» accepted (payesh ``parseNumber``); blank → None."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not (isinstance(value, float) and math.isnan(value)):
        return float(value)
    s = str(value).translate(_DIGITS).replace(",", "").replace("٬", "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_days(value: Any) -> int | None:
    """«40» / «۴۰ روز» → 40; «3 ماه» / «۶م» → 90 / 180 (a month = 30 days, as in payesh)."""
    s = str(value or "").translate(_DIGITS).strip()
    m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(ماه|م|month|months|m)?\s*(روز|day|days|d)?\s*$", s, re.I)
    if not m:
        return None
    n = float(m.group(1))
    if m.group(2):
        n *= 30
    n = int(round(n))
    return n if n > 0 else None


def days_label(days: int) -> str:
    months = days / 30
    mtxt = fa(f"{months:.1f}".rstrip("0").rstrip(".")) if months != int(months) else fa(int(months))
    return f"{fa(int(days))} روز (≈ {mtxt} ماه)"


def num_txt(v: float | int | None) -> str:
    if v is None:
        return "—"
    if float(v) == int(float(v)):
        return fa(f"{int(float(v)):,}".replace(",", "٬"))
    return fa(f"{float(v):g}")


# ------------------------------------------------------------------ settings
@dataclass
class PayeshSettings:
    span_days: int = DEFAULT_SPAN_DAYS
    req_domestic: int = DEFAULT_REQUIREMENT_DAYS["domestic"]
    req_foreign: int = DEFAULT_REQUIREMENT_DAYS["foreign"]
    rates: dict[str, dict[str, float | None]] = field(default_factory=dict)  # overrides only
    types: dict[str, str] = field(default_factory=dict)  # overrides only
    excluded: list[str] = field(default_factory=list)
    counts_mode: str = COUNTS_LATEST
    updated_by: str = ""
    updated_at: str = ""

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)

    def requirement_days(self, code: str) -> int:
        return self.req_foreign if self.item_type(code) == "foreign" else self.req_domestic

    def item_type(self, code: str) -> str:
        t = self.types.get(code)
        if t in TYPE_FA:
            return t
        row = CATALOG_BY_CODE.get(code)
        return row[7] if row else "domestic"

    def rate(self, code: str, side: str) -> float:
        """payesh ``effectiveRate``: a value the user typed wins (blank = 0), else the catalog."""
        ov = self.rates.get(code) or {}
        if side in ov:
            n = parse_number(ov.get(side))
            return float(n) if n is not None else 0.0
        row = CATALOG_BY_CODE.get(code)
        v = row[SIDE_COL[side]] if row else None
        return float(v) if v is not None else 0.0


def load_settings(db: Any) -> PayeshSettings:
    raw = db.get_setting(SETTINGS_KEY) if db is not None else None
    st = PayeshSettings()
    if not raw:
        return st
    try:
        d = json.loads(raw)
    except ValueError:
        return st
    if not isinstance(d, dict):
        return st
    for k in ("span_days", "req_domestic", "req_foreign"):
        n = parse_number(d.get(k))
        if n is not None and n > 0:
            setattr(st, k, int(round(n)))
    if isinstance(d.get("rates"), dict):
        st.rates = {str(c): {s: v for s, v in (r or {}).items() if s in SIDES}
                    for c, r in d["rates"].items() if str(c) in CATALOG_BY_CODE and isinstance(r, dict)}
    if isinstance(d.get("types"), dict):
        st.types = {str(c): t for c, t in d["types"].items() if str(c) in CATALOG_BY_CODE and t in TYPE_FA}
    if isinstance(d.get("excluded"), list):
        st.excluded = sorted({str(c) for c in d["excluded"] if str(c) in CATALOG_BY_CODE})
    if d.get("counts_mode") in COUNTS_MODE_FA:
        st.counts_mode = d["counts_mode"]
    st.updated_by = str(d.get("updated_by") or "")
    st.updated_at = str(d.get("updated_at") or "")
    return st


def save_settings(db: Any, st: PayeshSettings, user: dict | None = None) -> PayeshSettings:
    from bot.jalali import format_datetime, tehran_now

    if user:
        from bot.activity import resolve_display_name

        st.updated_by = f"{resolve_display_name(user)} ({user.get('bale_user_id')})"
    try:
        st.updated_at = format_datetime(tehran_now())
    except Exception:  # noqa: BLE001
        st.updated_at = ""
    db.set_setting(SETTINGS_KEY, st.to_json())
    return st


def reset_settings(db: Any, user: dict | None = None) -> PayeshSettings:
    return save_settings(db, PayeshSettings(), user)


def set_value(db: Any, key: str, value: Any, user: dict | None = None) -> PayeshSettings:
    """span_days / req_domestic / req_foreign (days; «۳ ماه» accepted) or counts_mode."""
    st = load_settings(db)
    if key == "counts_mode":
        if value not in COUNTS_MODE_FA:
            raise ValueError("حالت تعداد تاندیش نامعتبر است.")
        st.counts_mode = value
        return save_settings(db, st, user)
    if key not in ("span_days", "req_domestic", "req_foreign"):
        raise ValueError("تنظیم ناشناخته است.")
    n = parse_days(value)
    if n is None or n > 3650:
        raise ValueError("عدد روز نامعتبر است (عدد صحیح مثبت؛ مثلاً «۴۰» یا «۳ ماه»).")
    setattr(st, key, n)
    return save_settings(db, st, user)


def set_rates(db: Any, code: str, values: dict[str, Any], user: dict | None = None) -> PayeshSettings:
    code = str(code).translate(_DIGITS).strip()
    if code not in CATALOG_BY_CODE:
        raise ValueError(f"کد {fa(code)} در فهرست اقلام سیستم پایش نیست.")
    st = load_settings(db)
    cur = dict(st.rates.get(code) or {})
    for side, raw in values.items():
        if side not in SIDES:
            continue
        if raw is None:
            continue
        s = str(raw).strip()
        if s in {"-", "—", "پیش‌فرض", "پیشفرض", "default"}:
            cur.pop(side, None)
            continue
        n = parse_number(s)
        if n is None or n < 0:
            raise ValueError(f"نرخ {SIDE_FA[side]} نامعتبر است: {s}")
        cur[side] = n
    if cur:
        st.rates[code] = cur
    else:
        st.rates.pop(code, None)
    return save_settings(db, st, user)


def parse_rate_line(text: str) -> tuple[str, dict[str, Any]]:
    """«1581 1.3 0 0» / «۱۵۸۱ اسلب=۱٫۳ بیلت=۰» → (code, {side: value}).

    Positional order is اسلب بیلت بلوم (as in the payesh app); «-» = back to the default."""
    t = str(text or "").translate(_DIGITS).replace("،", " ").replace(",", " ").strip()
    parts = t.split()
    if not parts or not re.fullmatch(r"\d{4}", parts[0]):
        raise ValueError("قالب: کد چهاررقمی و سپس نرخ اسلب، بیلت، بلوم — مثلاً «1581 1.3 0 0».")
    code, rest = parts[0], parts[1:]
    if not rest:
        raise ValueError("بعد از کد، دست‌کم یک نرخ بنویسید.")
    vals: dict[str, Any] = {}
    named = {"اسلب": "slab", "بیلت": "billet", "بلوم": "bloom", "slab": "slab", "billet": "billet", "bloom": "bloom"}
    pos = 0
    for p in rest:
        if "=" in p or ":" in p:
            k, v = re.split(r"[=:]", p, maxsplit=1)
            side = named.get(k.strip().lower())
            if not side:
                raise ValueError(f"بخش «{k}» نامعتبر است (اسلب/بیلت/بلوم).")
            vals[side] = v
        else:
            if pos >= 3:
                raise ValueError("حداکثر سه نرخ (اسلب، بیلت، بلوم).")
            vals[SIDES[pos]] = p
            pos += 1
    return code, vals


def set_type(db: Any, code: str, type_: str, user: dict | None = None) -> PayeshSettings:
    code = str(code).translate(_DIGITS).strip()
    if code not in CATALOG_BY_CODE:
        raise ValueError(f"کد {fa(code)} در فهرست اقلام سیستم پایش نیست.")
    t = {"داخلی": "domestic", "خارجی": "foreign", "وارداتی": "foreign", "domestic": "domestic",
         "foreign": "foreign"}.get(str(type_).strip())
    if not t:
        raise ValueError("نوع باید «داخلی» یا «خارجی» باشد.")
    st = load_settings(db)
    if t == CATALOG_BY_CODE[code][7]:
        st.types.pop(code, None)
    else:
        st.types[code] = t
    return save_settings(db, st, user)


def toggle_excluded(db: Any, code: str, user: dict | None = None) -> tuple[PayeshSettings, bool]:
    code = str(code).translate(_DIGITS).strip()
    if code not in CATALOG_BY_CODE:
        raise ValueError(f"کد {fa(code)} در فهرست اقلام سیستم پایش نیست.")
    st = load_settings(db)
    ex = set(st.excluded)
    now_excluded = code not in ex
    if now_excluded:
        ex.add(code)
    else:
        ex.discard(code)
    st.excluded = sorted(ex)
    return save_settings(db, st, user), now_excluded


# ------------------------------------------------------------------ counts
@dataclass
class PayeshCounts:
    slab: float
    billet: float
    bloom: float
    source_fa: str
    report_date: str


def resolve_counts(db: Any, st: PayeshSettings | None = None, report_date: Any = None) -> PayeshCounts:
    from services.critical_items_report import critical_basis, get_today_counts, report_date_parts

    st = st or load_settings(db)
    y, m, d = report_date_parts(report_date)
    rdate = f"{y}/{m:02d}/{d:02d}"
    if st.counts_mode == COUNTS_LATEST:
        e = get_today_counts(db)
        if e:
            return PayeshCounts(float(e["slab"]), float(e["billet"]), float(e["bloom"]),
                                f"ثبت دستی {fa(e['entry_date'])}", rdate)
    basis = critical_basis(db, report_date)
    if basis is not None:
        src = (f"ثبت دستی امروز {fa(basis.manual_entry_date)}" if basis.manual_entry_date
               else f"میانگین ماهانهٔ لاگ توالی تاندیش {basis.basis_label()}")
        return PayeshCounts(float(basis.count_slab), float(basis.count_billet), float(basis.count_bloom), src, rdate)
    if st.counts_mode == COUNTS_LOG:
        e = get_today_counts(db)
        if e:
            return PayeshCounts(float(e["slab"]), float(e["billet"]), float(e["bloom"]),
                                f"آخرین ثبت دستی {fa(e['entry_date'])}", rdate)
    return PayeshCounts(float(DEFAULT_COUNTS["slab"]), float(DEFAULT_COUNTS["billet"]),
                        float(DEFAULT_COUNTS["bloom"]), "پیش‌فرض سیستم پایش (هنوز تعداد تاندیش ثبت نشده)", rdate)


def count_txt(v: float) -> str:
    return num_txt(round(v, 2) if v != int(v) else int(v))


# ------------------------------------------------------------------ engine
def _segments(inv: pd.DataFrame) -> pd.Series:
    from analytics.critical_items import segment_series

    return segment_series(inv)


def stock_by_code(inv: pd.DataFrame | None) -> dict[str, float]:
    """Company stock per 4-digit code (payesh: contractor rows «xxxx0000…» are not counted)."""
    out: dict[str, float] = {}
    if inv is None or inv.empty or "category_code" not in inv.columns:
        return out
    seg = _segments(inv)
    qty = pd.to_numeric(inv.get("quantity"), errors="coerce").fillna(0)
    for code, s, q in zip(inv["category_code"], seg, qty):
        c = str(code).strip().split(".")[0]
        if s == "contractor" or not c:
            continue
        out[c] = out.get(c, 0.0) + float(q)
    return out


def contractor_lines(inv: pd.DataFrame | None) -> list[dict[str, Any]]:
    """payesh «موجودی پیمانکار»: contractor ids merged, sorted by id."""
    if inv is None or inv.empty:
        return []
    seg = _segments(inv)
    merged: dict[str, dict[str, Any]] = {}
    qty = pd.to_numeric(inv.get("quantity"), errors="coerce").fillna(0)
    for (_, r), s, q in zip(inv.iterrows(), seg, qty):
        if s != "contractor":
            continue
        iid = str(r.get("id") or "").strip().upper()
        if not iid or iid.lower() == "nan":
            continue
        prev = merged.get(iid)
        if prev is None:
            name = str(r.get("product_name") or "").strip()
            merged[iid] = {"کد": str(r.get("category_code") or "").split(".")[0], "شرح": name if name != "nan" else "",
                           "ID": iid, "موجودی": float(q)}
        else:
            prev["موجودی"] += float(q)
    rows = [merged[k] for k in sorted(merged)]
    for r in rows:
        r["موجودی"] = int(r["موجودی"]) if float(r["موجودی"]).is_integer() else round(r["موجودی"], 3)
    return rows


def need_figures(code: str, counts: PayeshCounts, st: PayeshSettings, raw_stock: float) -> dict[str, Any]:
    """payesh ``needFigures`` — the same numbers on screen and in the Excel file."""
    span = st.span_days or DEFAULT_SPAN_DAYS
    rates = {s: st.rate(code, s) for s in SIDES}
    stock = math.ceil(float(raw_stock or 0))
    req = st.requirement_days(code)
    daily = (rates["slab"] * max(counts.slab, 0) + rates["billet"] * max(counts.billet, 0)
             + rates["bloom"] * max(counts.bloom, 0)) / span
    raw_need = daily * req - stock
    return {"rates": rates, "span": span, "req_days": req, "daily": daily, "stock": stock,
            "raw_need": raw_need, "need": math.ceil(raw_need),
            "tolerance": math.ceil(stock / daily) if daily else None}


@dataclass
class PayeshComputation:
    counts: PayeshCounts
    settings: PayeshSettings
    rows: list[dict[str, Any]]  # critical rows (need > 0), template columns
    all_items: list[dict[str, Any]]  # every catalog item with its figures
    contractor: list[dict[str, Any]]


def compute(db: Any, inv: pd.DataFrame | None, *, report_date: Any = None,
            st: PayeshSettings | None = None) -> PayeshComputation:
    st = st or load_settings(db)
    counts = resolve_counts(db, st, report_date)
    stock = stock_by_code(inv)
    rows: list[dict[str, Any]] = []
    all_items: list[dict[str, Any]] = []
    for item in CATALOG:
        code = item[0]
        f = need_figures(code, counts, st, stock.get(code, 0.0))
        excluded = code in st.excluded
        critical = f["raw_need"] > 0 and not excluded
        all_items.append({
            "کد چهاررقمی": code, "کد و شرح کالا": item[1], "نوع": TYPE_FA[st.item_type(code)],
            "دورهٔ نیاز (روز)": f["req_days"],
            "نرخ اسلب": f["rates"]["slab"], "نرخ بیلت": f["rates"]["billet"], "نرخ بلوم": f["rates"]["bloom"],
            "مصرف روزانه": round(f["daily"], 3), "موجودی": f["stock"], "نیاز": f["need"],
            "حد تحمل(روز)": f["tolerance"] if f["tolerance"] is not None else "",
            "وضعیت": "غیرفعال" if excluded else ("بحرانی" if critical else "کافی"),
            "توضیح": item[6], "_unit": item[2],
        })
        if critical:
            rows.append({
                "ردیف": len(rows) + 1, "کد چهاررقمی": code, "کد و شرح کالا": item[1],
                "موجودی": f["stock"], "واحد": item[2], "نیاز": f["need"],
                "حد تحمل(روز)": str(f["tolerance"]) if f["tolerance"] is not None else "",
            })
    return PayeshComputation(counts, st, rows, all_items, contractor_lines(inv))


def basis_sentence(c: PayeshCounts) -> str:
    """The payesh note, verbatim wording."""
    return (f"این آمار جهت ریخته گری بیلت تعداد {count_txt(c.billet)} تاندیش، بلوم تعداد {count_txt(c.bloom)} "
            f"تاندیش و اسلب حدود {count_txt(c.slab)} تاندیش در نظر گرفته شده است")


def method_note(st: PayeshSettings) -> str:
    return (f"روش پایش انبار: نیاز = (نرخ اسلب×تعداد اسلب + نرخ بیلت×تعداد بیلت + نرخ بلوم×تعداد بلوم) ÷ "
            f"{fa(st.span_days)} روز × دورهٔ نیاز (اقلام داخلی {fa(st.req_domestic)} روز، خارجی {fa(st.req_foreign)} روز) "
            "− موجودی شرکت؛ حد تحمل = موجودی ÷ مصرف روزانه.")


def fixed_notes(comp: PayeshComputation) -> list[str]:
    c = comp.counts
    notes = [basis_sentence(c), method_note(comp.settings),
             f"تاریخ گزارش: {fa(c.report_date)} — منبع تعداد تاندیش: {c.source_fa}."]
    if comp.settings.excluded:
        notes.append("اقلام غیرفعال در تنظیمات: " + "، ".join(fa(x) for x in comp.settings.excluded))
    return notes


def sheets(comp: PayeshComputation) -> list[dict[str, Any]]:
    """Template sheets for ``services.critical_report_archive`` (company / contractor / settings)."""
    date = comp.counts.report_date
    y, m = (date.split("/") + ["", ""])[:2]
    ym = f"{y}{m}"
    fixed = fixed_notes(comp)
    return [
        {"segment": "company", "name": f"{ym} اقلام بحرانی"[:31],
         "title": f"لیست اقلام بحرانی نسوز تاندیش ( {date} )",
         "columns": COLUMNS, "rows": comp.rows, "bold_rows": [],
         "empty_message": "با تنظیمات فعلی، قلمی با نیاز مثبت (کسری) نیست.", "fixed_notes": fixed},
        {"segment": "contractor", "name": "موجودی پیمانکار",
         "title": f"موجودی پیمانکار نسوز تاندیش ( {date} )",
         "columns": CONTRACTOR_COLUMNS, "rows": comp.contractor, "bold_rows": [],
         "empty_message": "ردیف پیمانکار (شناسهٔ «xxxx0000…») در منبع اصلی نیست.",
         "fixed_notes": ["فهرست موجودی پیمانکار مثل سیستم پایش: شناسه‌های پیمانکار، تجمیع‌شده به ازای هر شناسه."]},
        {"segment": "settings", "name": "تنظیمات و محاسبه",
         "title": f"تنظیمات و محاسبهٔ همهٔ اقلام سیستم پایش ( {date} )",
         "columns": SETTINGS_COLUMNS,
         "rows": [{k: v for k, v in r.items() if not k.startswith("_")} for r in comp.all_items],
         "bold_rows": [], "empty_message": "", "fixed_notes": fixed[:3]},
    ]


# ------------------------------------------------------------------ texts
def settings_text_fa(db: Any, st: PayeshSettings | None = None) -> str:
    st = st or load_settings(db)
    c = resolve_counts(db, st)
    lines = [
        "⚙️ تنظیمات اقلام بحرانی — روش پایش انبار",
        f"• تعداد تاندیش در دورهٔ شمارش: اسلب {count_txt(c.slab)} | بیلت {count_txt(c.billet)} | بلوم {count_txt(c.bloom)}",
        f"  منبع: {c.source_fa} — حالت: {COUNTS_MODE_FA[st.counts_mode]}",
        f"• تعداد روزِ دورهٔ شمارش تاندیش (مخرج مصرف روزانه): {days_label(st.span_days)}",
        f"• دورهٔ نیاز اقلام داخلی: {days_label(st.req_domestic)}",
        f"• دورهٔ نیاز اقلام خارجی: {days_label(st.req_foreign)}",
        f"• نرخ‌های تغییر‌یافته نسبت به پیش‌فرض پایش: {fa(len(st.rates))} قلم"
        + (" (" + "، ".join(fa(k) for k in sorted(st.rates)) + ")" if st.rates else ""),
        f"• نوع تغییر‌یافته: {fa(len(st.types))} قلم"
        + (" (" + "، ".join(f"{fa(k)}={TYPE_FA[v]}" for k, v in sorted(st.types.items())) + ")" if st.types else ""),
        "• اقلام غیرفعال: " + ("، ".join(fa(x) for x in st.excluded) if st.excluded else "ندارد"),
        f"• فهرست اقلام سیستم پایش: {fa(len(CATALOG))} قلم",
    ]
    if st.updated_at:
        lines.append(f"آخرین تغییر: {fa(st.updated_at)}" + (f" — {st.updated_by}" if st.updated_by else ""))
    return "\n".join(lines)


def rates_table_fa(db: Any, side: str | None = None, st: PayeshSettings | None = None) -> str:
    st = st or load_settings(db)
    lines = ["نرخ مصرف هر تاندیش (اسلب | بیلت | بلوم) — نوع — دورهٔ نیاز:"]
    for item in CATALOG:
        code = item[0]
        mark = "✏️" if code in st.rates or code in st.types else ""
        off = " ⛔غیرفعال" if code in st.excluded else ""
        lines.append(
            f"{fa(code)} {item[1]}: {num_txt(st.rate(code, 'slab'))} | {num_txt(st.rate(code, 'billet'))} | "
            f"{num_txt(st.rate(code, 'bloom'))} — {TYPE_FA[st.item_type(code)]} {fa(st.requirement_days(code))} روز {mark}{off}"
        )
    return "\n".join(lines)


BOT_TOP_ROWS = 15


def bot_lines(comp: PayeshComputation, top: int = BOT_TOP_ROWS) -> list[str]:
    from services.units import unit_fa

    lines = [basis_sentence(comp.counts) + ".",
             f"• اقلام بحرانی شرکت: {fa(len(comp.rows))} قلم"
             + ("" if comp.rows else " — با تنظیمات فعلی قلمی با نیاز مثبت نیست")]
    for r in comp.rows[:top]:
        lines.append(f"  {fa(r['کد چهاررقمی'])} {r['کد و شرح کالا']} — موجودی {num_txt(r['موجودی'])} "
                     f"{unit_fa(r['واحد'])} | نیاز: {num_txt(r['نیاز'])} | حد تحمل(روز): {fa(r['حد تحمل(روز)'] or '—')}")
    if len(comp.rows) > top:
        lines.append(f"  … و {fa(len(comp.rows) - top)} قلم دیگر (در PDF/اکسل)")
    lines.append(f"• موجودی پیمانکار: {fa(len(comp.contractor))} شناسه (PDF جداگانه و شیت «موجودی پیمانکار»)")
    lines.append("• شیت «تنظیمات و محاسبه» در اکسل: نرخ‌ها، نوع، دورهٔ نیاز، مصرف روزانه، نیاز و حد تحمل همهٔ اقلام.")
    return lines
