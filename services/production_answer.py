"""«تولید چقدر بود؟» — answers production questions from the database (v1.7.22).

With the manual «📝 آمار تولید» entry removed, production per section (تن) and the melt count come
from the three per-section monthly consumption files (PRODUCT / NO. HEAT rows) through the same
overlay every report uses (``db.get_main_goal_production_by_key``); months that have no such files
fall back to the stored (legacy) production rows. Rules only (no LLM). Shared by the bot's free
text, the 🤖 assistant (bot + web) and the smokes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from bot.jalali import PERSIAN_MONTH_NAMES

FEATURES_ANY = ("main_goal", "report_critical")
SECTIONS = ("billet", "bloom", "slab")
SECTION_FA = {"billet": "بیلت", "bloom": "بلوم", "slab": "اسلب"}
_TRIGGER = re.compile(r"تولید|تناژ|چند تن|چقدر (شمش|بیلت|بلوم|اسلب)|ذوب")
_QUESTION = re.compile(r"چقد|چه ?قد|چند|میزان|مقدار|امار|تناژ|بود|شد|کردیم|داشتیم|مجموع|جمع|کل")
_NOT = re.compile(r"مواد|لازم|نیاز|مصرف|موجود|تاندیش|توالی|سکوئنس|سکانس|پیش ?بینی|هدف|گزارش را|بفرست")


@dataclass
class ProductionQuestion:
    months: list[tuple[int, int]] = field(default_factory=list)  # empty = latest month with data
    section: str | None = None
    label: str = ""


def parse(text: str) -> ProductionQuestion | None:
    from services import assistant_brain as ab

    t = ab.normalize(text)
    if not t or not _TRIGGER.search(t) or not _QUESTION.search(t) or _NOT.search(t):
        return None
    if not re.search(r"تولید|تناژ|ذوب", t):
        return None
    # «ذوب» alone is a tundish/sequence question — only take it together with «تولید/تناژ»
    if re.search(r"ذوب", t) and not re.search(r"تولید|تناژ", t):
        return None
    q = ProductionQuestion(section=ab.parse_section(t))
    p = ab.parse_period(t)
    if p:
        q.label = str(p.get("label") or "")
        months = list(p.get("months") or [])
        if not months and p.get("start") and p.get("end"):
            import jdatetime

            a = jdatetime.date.fromgregorian(date=p["start"])
            b = jdatetime.date.fromgregorian(date=p["end"])
            y, m = a.year, a.month
            while (y, m) <= (b.year, b.month):
                months.append((y, m))
                m += 1
                if m > 12:
                    m, y = 1, y + 1
        q.months = months
    return q


def _fa(n: Any, nd: int = 0) -> str:
    from services.period_select import fa

    return fa(f"{float(n):,.{nd}f}")


def _ton(x: float) -> str:
    """۲۲٬۶۴۰ (no «.0» for whole tons; one decimal otherwise)."""
    x = float(x)
    return _fa(x, 0 if abs(x - round(x)) < 0.05 else 1)


def _source_fa(row: dict) -> str:
    from services import monthly_sections as msec

    if row.get("tonnage_source") == "monthly_sections":
        secs = list(row.get("tonnage_sections") or [])
        if len(secs) == len(msec.SECTIONS):
            return "از فایل‌های مصرف ماهیانهٔ بخش‌ها (PRODUCT)"
        return ("از فایل‌های مصرف ماهیانه فقط برای " + "، ".join(msec.SECTION_FA[s] for s in secs)
                + " (بقیه از آمار قدیمی ثبت‌شده)")
    return "از آمار تولید ثبت‌شدهٔ قبلی (فایل ماهیانه‌ای برای این ماه نیست)"


def available_months(db: Any) -> list[tuple[int, int]]:
    from services import main_goal_persist as mgp

    out = []
    for r in db.list_main_goal_production():
        if mgp.is_provisional_production(r):
            continue
        if float(r.get("total_tons") or 0) > 0 and r.get("year") and r.get("month"):
            out.append((int(r["year"]), int(r["month"])))
    return sorted(set(out))


def answer(db: Any, q: ProductionQuestion) -> tuple[str, bool, dict[str, Any]]:
    """(text, ok, facts) — never guesses: a month without data says so."""
    from services import main_goal_persist as mgp

    have = available_months(db)
    months = list(q.months) or ([have[-1]] if have else [])
    secs = [q.section] if q.section else list(SECTIONS)
    if not months:
        return ("برای تولید هنوز هیچ دادهٔ ماهانه‌ای ثبت نشده است. فایل مصرف ماهیانهٔ بیلت/بلوم/اسلب را از "
                "«📤 ورود فایل‌ها» بفرستید."), False, {}
    lines = ["🏭 آمار تولید" + (f" — {SECTION_FA[q.section]}" if q.section else "")]
    facts: dict[str, Any] = {}
    tot = {s: 0.0 for s in SECTIONS}
    melts = 0.0
    got = 0
    for y, m in months:
        row = db.get_main_goal_production_by_key(f"m:{y:04d}-{m:02d}")
        label = f"{PERSIAN_MONTH_NAMES.get(m, m)} {y}"
        if not row or mgp.is_provisional_production(row) or not float(row.get("total_tons") or 0):
            lines.append(f"• {label}: دادهٔ تولید ثبت نشده")
            continue
        got += 1
        vals = {s: float(row.get(f"{s}_tons") or 0) for s in SECTIONS}
        for s in SECTIONS:
            tot[s] += vals[s]
        mc = float(row.get("melt_count") or 0)
        melts += mc
        part = " | ".join(f"{SECTION_FA[s]}: {_ton(vals[s])} تن" for s in secs)
        if not q.section:
            part += f" | جمع: {_ton(sum(vals.values()))} تن"
        if mc > 0 and not q.section:
            part += f" | ذوب: {_fa(mc)}"
        lines.append(f"• {label}: {part}")
        lines.append(f"   ({_source_fa(row)})")
        facts[f"{y}-{m:02d}"] = dict(vals, total=sum(vals.values()), melts=mc, source=row.get("tonnage_source"))
    if got > 1:
        lines.append("جمع بازه: " + " | ".join(f"{SECTION_FA[s]}: {_ton(tot[s])} تن" for s in secs)
                     + ("" if q.section else f" | کل: {_ton(sum(tot.values()))} تن"
                        + (f" | ذوب: {_fa(melts)}" if melts else "")))
    if not got:
        recent = "، ".join(f"{PERSIAN_MONTH_NAMES.get(m, m)} {y}" for y, m in have[-6:]) or "—"
        lines.append(f"ماه‌های دارای آمار: {recent}")
        return "\n".join(lines), False, facts
    if not q.months:
        lines.append("(آخرین ماه دارای آمار؛ برای ماه دیگر نام ماه را بنویسید.)")
    return "\n".join(lines), True, facts
