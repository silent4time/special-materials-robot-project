"""هشدار ماهانهٔ آپلود فایل‌ها (v1.7.22) — جایگزین یادآور «۴ ورودی هدف اصلی/آمار تولید».

Shared by bot (settings UI + scheduler tick in ``main.py``) and web (``/settings/reminders``).
Config + state live in ``bot_settings`` as JSON so both processes read the same values and the
schedule survives restarts; the web panel never calls Bale directly — its «ارسال همین حالا» sets a
flag that the bot's tick picks up (≤ ~1 دقیقه).

Rules (Jalali calendar, Asia/Tehran):
  • فایل‌های لازم برای «ماه قبل» (ماه جلالیِ کامل‌شده):
      1-3) مصرف ماهیانهٔ بیلت (4-13) / بلوم (4-12) / اسلب (4-11) — هر بخش یک فایل جدا؛ تناژ تولید و
           تعداد ذوب هر بخش (PRODUCT / NO. HEAT) و «مجموع بخش‌ها» از همین‌ها حساب می‌شود.
      4)   «گزارش جامع تاندیش در سکوئنس» (یک فایل برای هر سه بخش؛ بخشی که آن ماه تولید نداشته
           لازم نیست) — «مصرف تاندیش» وضعیت کامل بودن ماه در جدول «هدف اصلی» را می‌سازد.
    (موجودی روزانهٔ انبار و منبع اصلی ماهانه نیستند.)
  • اولین پیام: اول هر ماه جلالی، از ساعت ``hour`` (پیش‌فرض ۹ صبح تهران). اگر ربات آن روز خاموش
    بود/هشدار تازه فعال شد، در اولین فرصت بعدی (ولی فقط در بازهٔ ``hour``..``hour_end``) ارسال می‌شود.
  • تا کامل شدن همهٔ فایل‌ها هر ``repeat_hours`` (پیش‌فرض ۲۴) ساعت فقط فایل‌های باقی‌مانده تکرار می‌شود.
  • زمان آخرین ارسال هر ماه در ``bot_settings`` ذخیره می‌شود (پس از ری‌استارت تکراری نمی‌رود).
  • گیرندگان: همهٔ کاربران فعال با دسترسی «📤 ورود فایل‌ها» (آپلود) + نقش‌ها/کاربران اضافهٔ انتخابی.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import jdatetime

from bot.jalali import format_month_year, tehran_now
from config import ROLES

logger = logging.getLogger(__name__)

# v1.7.22: new keys (the old «۴ ورودی/آمار تولید» config is ignored so a stale "disabled" value
# can't silence the new alarm)
SETTING_KEY = "monthly_upload_alarm_config"
STATE_KEY = "monthly_upload_alarm_state"
FORCE_KEY = "monthly_upload_alarm_force"

REPORT_LABEL_FA = "فایل‌های ماهانهٔ ربات"
SECTIONS = ("billet", "bloom", "slab")
SECTION_FA = {"billet": "بیلت", "bloom": "بلوم", "slab": "اسلب"}
SECTION_CODE = {"billet": "4-13", "bloom": "4-12", "slab": "4-11"}
SEQUENCE_KEY = "sequence"
SEQUENCE_LABEL_FA = "📤 گزارش جامع تاندیش در سکوئنس"
FILES_FA = (
    "مصرف ماهیانهٔ بیلت (4-13)، مصرف ماهیانهٔ بلوم (4-12)، مصرف ماهیانهٔ اسلب (4-11)، "
    "گزارش جامع تاندیش در سکوئنس"
)

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "roles": [],       # extra roles that also get the alarm (uploaders are always included)
    "user_ids": [],    # extra Bale ids
    "hour": 9,         # first send / earliest hour of day (Tehran)
    "hour_end": 21,    # no automatic send from this hour until `hour` next morning
    "repeat_hours": 24,
    "window_months": 1,  # how many recent complete months are watched (1 = only the previous month)
}
LIMITS: dict[str, tuple[int, int]] = {
    "hour": (0, 22),
    "hour_end": (1, 24),
    "repeat_hours": (1, 168),
    "window_months": (1, 6),
}
FIELD_LABELS_FA = {
    "hour": "ساعت شروع ارسال (تهران)",
    "hour_end": "ساعت پایان ارسال خودکار (تهران؛ شب‌ها پیام نمی‌رود)",
    "repeat_hours": "تکرار تا کامل شدن فایل‌ها (هر چند ساعت)",
    "window_months": "تعداد ماه‌های اخیر که پیگیری می‌شود",
}
RETRY_AFTER_MINUTES = 15


def can_edit(user: dict | None) -> bool:
    from services import permissions as perm

    return perm.can(user, perm.REMINDERS)


# ---------------------------------------------------------------- config
def normalize_config(raw: dict | None) -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    raw = raw or {}
    cfg["enabled"] = bool(raw.get("enabled", DEFAULTS["enabled"]))
    roles = raw.get("roles", DEFAULTS["roles"])
    cfg["roles"] = [r for r in ROLES if r in set(roles or [])]
    ids = []
    for v in raw.get("user_ids") or []:
        sv = str(v).strip()
        if sv and sv not in ids:
            ids.append(sv)
    cfg["user_ids"] = ids
    for key, (lo, hi) in LIMITS.items():
        try:
            val = int(raw.get(key, DEFAULTS[key]))
        except (TypeError, ValueError):
            val = int(DEFAULTS[key])
        cfg[key] = max(lo, min(hi, val))
    if cfg["hour_end"] <= cfg["hour"]:
        cfg["hour_end"] = min(24, cfg["hour"] + 1)
    return cfg


def validate_numbers(values: dict[str, Any]) -> tuple[dict[str, int], list[str]]:
    """Strict validation for user input; returns (clean, errors_fa)."""
    clean: dict[str, int] = {}
    errors: list[str] = []
    for key, (lo, hi) in LIMITS.items():
        if key not in values:
            continue
        try:
            val = int(str(values[key]).strip().translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")))
        except (TypeError, ValueError):
            errors.append(f"{FIELD_LABELS_FA[key]}: عدد صحیح وارد کنید.")
            continue
        if not lo <= val <= hi:
            errors.append(f"{FIELD_LABELS_FA[key]}: باید بین {lo} و {hi} باشد.")
            continue
        clean[key] = val
    if "hour" in clean and "hour_end" in clean and clean["hour_end"] <= clean["hour"]:
        errors.append("ساعت پایان ارسال باید بعد از ساعت شروع باشد.")
    return clean, errors


def load_config(db: Any) -> dict[str, Any]:
    try:
        raw = db.get_setting(SETTING_KEY)
        return normalize_config(json.loads(raw) if raw else None)
    except Exception:  # noqa: BLE001
        logger.exception("reminder config load failed")
        return normalize_config(None)


def save_config(db: Any, cfg: dict[str, Any], *, updated_by: Any = None) -> dict[str, Any]:
    clean = normalize_config(cfg)
    db.set_setting(SETTING_KEY, json.dumps(clean, ensure_ascii=False), updated_by=updated_by)
    return clean


def load_state(db: Any) -> dict[str, Any]:
    try:
        raw = db.get_setting(STATE_KEY)
        st = json.loads(raw) if raw else {}
        return st if isinstance(st, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_state(db: Any, state: dict[str, Any]) -> None:
    db.set_setting(STATE_KEY, json.dumps(state, ensure_ascii=False), updated_by="scheduler")


def request_force_send(db: Any, *, requested_by: Any) -> None:
    db.set_setting(
        FORCE_KEY,
        json.dumps({"by": str(requested_by), "at": tehran_now().isoformat()}),
        updated_by=requested_by,
    )


# ---------------------------------------------------------------- recipients
def resolve_recipients(db: Any, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Everyone allowed to upload the files («📤 ورود فایل‌ها») + the optional extras."""
    from services import permissions as perm

    roles = set(cfg.get("roles") or [])
    ids = {str(x) for x in cfg.get("user_ids") or []}
    out = []
    for u in db.list_users(active_only=True):
        if (perm.can(u, perm.FILE_INPUTS) or u.get("role") in roles
                or str(u.get("bale_user_id")) in ids):
            out.append(u)
    return out


# ---------------------------------------------------------------- status
def _prev_month(y: int, m: int, k: int = 1) -> tuple[int, int]:
    idx = y * 12 + (m - 1) - k
    return idx // 12, idx % 12 + 1


def month_key(y: int, m: int) -> str:
    """Same as ``PeriodKey.key()`` for month periods."""
    return f"m:{y:04d}-{m:02d}"


def state_key(y: int, m: int) -> str:
    return f"{y:04d}-{m:02d}"


def _fa(n: Any) -> str:
    from services.period_select import fa

    return fa(str(n))


@dataclass
class Item:
    key: str            # monthly:billet | sequence
    label_fa: str
    present: bool
    detail_fa: str = ""


@dataclass
class MonthStatus:
    year: int
    month: int
    items: list[Item]

    @property
    def missing(self) -> list[Item]:
        return [i for i in self.items if not i.present]

    @property
    def complete(self) -> bool:
        return not self.missing

    @property
    def label(self) -> str:
        return format_month_year(self.year, self.month)

    @property
    def skey(self) -> str:
        return state_key(self.year, self.month)


def month_status(db: Any, y: int, m: int) -> MonthStatus:
    """Which of the month's required files are already in the bot (one source for bot + web)."""
    from services import main_goal_persist as mgp
    from services import monthly_sections as msec

    items: list[Item] = []
    for s in SECTIONS:
        items.append(Item(
            f"monthly:{s}", f"📥 مصرف ماهیانه {SECTION_FA[s]} ({SECTION_CODE[s]})",
            msec.has_month(db, s, y, m)))
    parts = mgp._missing_parts(db, month_key(y, m))
    seq_missing = [p.replace("مصرف تاندیش", "", 1).strip() for p in parts if p.startswith("مصرف تاندیش")]
    items.append(Item(
        SEQUENCE_KEY, SEQUENCE_LABEL_FA, not seq_missing,
        ("بخش‌های بدون لاگ: " + "، ".join(seq_missing)) if seq_missing else ""))
    return MonthStatus(y, m, items)


@dataclass
class ReminderStatus:
    today: jdatetime.date
    months: list[MonthStatus]  # oldest → newest (the last one is the previous month)
    prev_month: tuple[int, int]
    prev_present: bool
    missing: list[tuple[int, int]] = field(default_factory=list)
    missing_parts: dict[str, list[str]] = field(default_factory=dict)  # period_key → labels
    phase: str = "ok"  # ok | pending

    def month(self, y: int, m: int) -> MonthStatus | None:
        return next((ms for ms in self.months if (ms.year, ms.month) == (y, m)), None)

    def parts_for(self, y: int, m: int) -> list[str]:
        return self.missing_parts.get(month_key(y, m)) or ["هیچ ورودی ثبت نشده"]

    @property
    def missing_labels(self) -> list[str]:
        return [format_month_year(y, m) for y, m in self.missing]

    @property
    def required(self) -> list[tuple[int, int, bool]]:
        return [(ms.year, ms.month, ms.complete) for ms in self.months]

    def phase_fa(self) -> str:
        return {
            "ok": "✅ همهٔ فایل‌های ماه‌های پیگیری‌شده آپلود شده‌اند",
            "pending": "🔔 فایل آپلودنشده دارد — هشدار هر ۲۴ ساعت تکرار می‌شود",
        }.get(self.phase, self.phase)


DISABLED_FA = "⏸ غیرفعال — هشدار ارسال نمی‌شود"


def status_label_fa(status: "ReminderStatus", cfg: dict[str, Any]) -> str:
    """Settings screens (bot + web): «غیرفعال» while the alarm is off, else the phase."""
    if not cfg.get("enabled"):
        return DISABLED_FA
    if status.phase == "pending":
        return f"🔔 فایل آپلودنشده دارد — هشدار هر {_fa(cfg.get('repeat_hours', 24))} ساعت تکرار می‌شود"
    return status.phase_fa()


def compute_status(db: Any, cfg: dict[str, Any], *, today: jdatetime.date | None = None) -> ReminderStatus:
    today = today or jdatetime.date.fromgregorian(date=tehran_now().date())
    window = int(cfg.get("window_months") or DEFAULTS["window_months"])
    months: list[MonthStatus] = []
    for k in range(window, 0, -1):
        y, m = _prev_month(today.year, today.month, k)
        months.append(month_status(db, y, m))
    prev = _prev_month(today.year, today.month, 1)
    missing = [(ms.year, ms.month) for ms in months if not ms.complete]
    parts = {month_key(ms.year, ms.month): [i.label_fa.lstrip("📥📤 ").strip() for i in ms.missing] for ms in months
             if not ms.complete}
    last = months[-1] if months else None
    return ReminderStatus(
        today=today, months=months, prev_month=prev,
        prev_present=bool(last and last.complete),
        missing=missing, missing_parts=parts, phase="pending" if missing else "ok",
    )


# ---------------------------------------------------------------- text
def _date_s(d: jdatetime.date) -> str:
    return f"{d.year:04d}/{d.month:02d}/{d.day:02d}"


def build_reminder_text(
    status: ReminderStatus, *, forced: bool = False, reason: str | None = None,
    rounds: dict[str, int] | None = None,
) -> str:
    """The alarm text. ``reason``: "start" (first message of the month) | "repeat" | forced."""
    repeat = reason == "repeat"
    head = "🔔 یادآوری ۲۴ ساعتهٔ آپلود فایل‌های ماهانه" if repeat else "🔔 هشدار ماهانه: آپلود فایل‌های ماه قبل"
    lines = [head, f"📅 امروز {_date_s(status.today)}", ""]
    pending = [ms for ms in status.months if not ms.complete]
    if not pending:
        lines.append("✅ همهٔ فایل‌های لازم آپلود شده‌اند؛ نیازی به اقدام نیست.")
    for ms in pending:
        lines.append(f"فایل‌های لازم برای «{ms.label}»:")
        lines.append("آپلودنشده:")
        for it in ms.missing:
            lines.append(f"• {it.label_fa}" + (f" — {it.detail_fa}" if it.detail_fa else ""))
        done = [it for it in ms.items if it.present]
        if done:
            lines.append("✅ آپلودشده: " + "، ".join(it.label_fa.lstrip("📥📤 ").strip() for it in done))
        lines.append("")
    if pending:
        lines.append("مسیر ربات: 📤 ورود فایل‌ها ← «📥 مصرف ماهیانه» (برای هر بخش یک فایل جدا) و «📤 گزارش جامع تاندیش در سکوئنس».")
        lines.append("یا پنل وب: /files — راهنمای تهیهٔ فایل: دکمهٔ «❓ راهنمای تهیهٔ فایل».")
        lines.append("فایل Total (4-14) لازم نیست؛ مجموع بخش‌ها و آمار تولید از همین فایل‌ها حساب می‌شود.")
        lines.append("تا کامل شدن همهٔ فایل‌ها، این پیام هر ۲۴ ساعت فقط برای فایل‌های باقی‌مانده تکرار می‌شود.")
    if forced:
        lines.append("")
        lines.append("(ارسال دستی از تنظیمات هشدار)")
    return "\n".join(lines).rstrip()


def _fmt_dt(iso: str | None) -> str:
    if not iso:
        return "—"
    try:
        d = datetime.fromisoformat(iso)
        j = jdatetime.datetime.fromgregorian(datetime=d)
        return f"{j.year:04d}/{j.month:02d}/{j.day:02d} {j.hour:02d}:{j.minute:02d}"
    except ValueError:
        return iso


def next_send_fa(status: ReminderStatus, state: dict[str, Any], cfg: dict[str, Any],
                 now: datetime | None = None) -> str:
    """When the next automatic message goes out (for the owner/manager status screens)."""
    if not cfg.get("enabled"):
        return "—"
    if not status.missing:
        return "نیازی نیست (همه کامل است)"
    now = now or tehran_now()
    due_at = None
    for y, m in status.missing:
        ms = (state.get("months") or {}).get(state_key(y, m)) or {}
        last = ms.get("last_sent_at") if ms.get("first_sent_at") else None
        try:
            t = (datetime.fromisoformat(last) + timedelta(hours=int(cfg["repeat_hours"]))) if last else now
        except ValueError:
            t = now
        due_at = t if due_at is None else min(due_at, t)
    due_at = max(due_at or now, now)
    hour, end = int(cfg["hour"]), int(cfg["hour_end"])
    if due_at.hour >= end:
        due_at = (due_at + timedelta(days=1)).replace(hour=hour, minute=0, second=0, microsecond=0)
    elif due_at.hour < hour:
        due_at = due_at.replace(hour=hour, minute=0, second=0, microsecond=0)
    return _fmt_dt(due_at.replace(tzinfo=None).isoformat())


def status_lines(db: Any, cfg: dict[str, Any] | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    """Structured status (web page + bot text share it)."""
    cfg = cfg or load_config(db)
    st = compute_status(db, cfg)
    state = load_state(db)
    rows = []
    for ms in st.months:
        ss = (state.get("months") or {}).get(ms.skey) or {}
        rows.append({
            "label": ms.label, "complete": ms.complete, "items": ms.items,
            "first_sent": _fmt_dt(ss.get("first_sent_at")), "last_sent": _fmt_dt(ss.get("last_sent_at")),
            "rounds": int(ss.get("rounds") or 0), "completed_at": _fmt_dt(ss.get("completed_at")),
        })
    return {"status": st, "state": state, "rows": rows, "next_send": next_send_fa(st, state, cfg, now),
            "recipients": resolve_recipients(db, cfg), "last_result": state.get("last_result")}


def status_text(db: Any, cfg: dict[str, Any] | None = None) -> str:
    """Settings-screen summary (config + recipients + per-file status)."""
    cfg = cfg or load_config(db)
    info = status_lines(db, cfg)
    st, recips = info["status"], info["recipients"]
    roles_fa = "، ".join(ROLES.get(r, r) for r in cfg["roles"]) or "—"
    lines = [
        "🔔 هشدار ماهانهٔ آپلود فایل‌ها",
        f"وضعیت هشدار: {'✅ فعال' if cfg['enabled'] else '⏸ غیرفعال'}",
        "گیرندگان: همهٔ کاربران با دسترسی «📤 ورود فایل‌ها»"
        + (f" + نقش‌های اضافه: {roles_fa}" if cfg["roles"] else "")
        + (f" + {len(cfg['user_ids'])} کاربر خاص" if cfg["user_ids"] else ""),
        f"دریافت‌کنندگان فعلی ({len(recips)}): "
        + ("، ".join((u.get('display_name') or str(u['bale_user_id'])) for u in recips) or "—"),
        "",
        f"• {FIELD_LABELS_FA['hour']}: {cfg['hour']}",
        f"• {FIELD_LABELS_FA['hour_end']}: {cfg['hour_end']}",
        f"• {FIELD_LABELS_FA['repeat_hours']}: {cfg['repeat_hours']}",
        f"• {FIELD_LABELS_FA['window_months']}: {cfg['window_months']}",
        "",
    ]
    for r in info["rows"]:
        lines.append(f"{'✅' if r['complete'] else '❌'} {r['label']}")
        for it in r["items"]:
            lines.append(f"   {'✅' if it.present else '❌'} {it.label_fa}" + (f" — {it.detail_fa}" if it.detail_fa and not it.present else ""))
        if r["first_sent"] != "—":
            lines.append(f"   اولین هشدار: {r['first_sent']} | آخرین: {r['last_sent']} | دفعات: {r['rounds']}")
    lines.append(f"وضعیت فعلی: {status_label_fa(st, cfg)}")
    lines.append(f"هشدار بعدی: {info['next_send']}")
    last = info["last_result"]
    if last:
        lines.append(
            f"آخرین ارسال: {last.get('at_fa') or last.get('at')} — موفق {last.get('sent', 0)}، "
            f"ناموفق {len(last.get('failed') or [])}{' (دستی)' if last.get('forced') else ''}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------- scheduling
def should_send(status: ReminderStatus, state: dict[str, Any], cfg: dict[str, Any], now: datetime) -> str | None:
    """Return "start" | "repeat" if an automatic alarm is due now, else None."""
    if not cfg.get("enabled") or not status.missing:
        return None
    if not (int(cfg["hour"]) <= now.hour < int(cfg["hour_end"])):
        return None
    retry = state.get("retry_after")
    if retry:
        try:
            if now.replace(tzinfo=None) < datetime.fromisoformat(retry).replace(tzinfo=None):
                return None
        except ValueError:
            pass
    reason = None
    gap = timedelta(hours=int(cfg["repeat_hours"])) - timedelta(minutes=2)
    for y, m in status.missing:
        ss = (state.get("months") or {}).get(state_key(y, m)) or {}
        if not ss.get("first_sent_at"):
            return "start"
        try:
            last = datetime.fromisoformat(ss.get("last_sent_at") or ss["first_sent_at"])
        except ValueError:
            return "start"
        if now.replace(tzinfo=None) - last.replace(tzinfo=None) >= gap:
            reason = "repeat"
    return reason


@dataclass
class SendResult:
    sent: int
    failed: list[str]
    recipients: int
    text: str
    reason: str | None


def _sync_completed(status: ReminderStatus, state: dict[str, Any], now: datetime) -> bool:
    """Stop the alarm of finished months; reopen a month whose file vanished. True if state changed."""
    changed = False
    months = state.setdefault("months", {})
    for ms in status.months:
        ss = months.get(ms.skey)
        if ms.complete:
            if ss and not ss.get("completed_at"):
                ss["completed_at"] = now.replace(tzinfo=None).isoformat()
                changed = True
        elif ss and ss.get("completed_at"):
            months.pop(ms.skey, None)  # became incomplete again → a fresh alarm cycle
            changed = True
    return changed


def send_reminder(
    client: Any,
    db: Any,
    *,
    forced: bool = False,
    reason: str | None = None,
    cfg: dict[str, Any] | None = None,
    status: ReminderStatus | None = None,
    now: datetime | None = None,
) -> SendResult:
    cfg = cfg or load_config(db)
    status = status or compute_status(db, cfg)
    now = now or tehran_now()
    naive_now = now.replace(tzinfo=None)
    text = build_reminder_text(status, forced=forced, reason=reason)
    recips = resolve_recipients(db, cfg)
    state = load_state(db)
    today_s = _date_s(status.today)
    claimed: dict[str, Any] = {}
    if not forced and recips:
        # claim BEFORE sending: a crash/restart in the middle can't produce a duplicate round
        months = state.setdefault("months", {})
        for y, m in status.missing:
            k = state_key(y, m)
            claimed[k] = dict(months.get(k) or {}) or None
            ss = months.setdefault(k, {})
            ss.pop("completed_at", None)
            ss.setdefault("first_sent_at", naive_now.isoformat())
            ss["last_sent_at"] = naive_now.isoformat()
            ss["rounds"] = int(ss.get("rounds") or 0) + 1
            ss["last_missing"] = [i.key for ms in status.months if (ms.year, ms.month) == (y, m) for i in ms.missing]
        state.pop("retry_after", None)
        save_state(db, state)
    sent = 0
    failed: list[str] = []
    for u in recips:
        uid = str(u["bale_user_id"])
        try:
            client.send_message(uid, text)
            sent += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("reminder send failed to %s: %s", uid, exc)
            failed.append(uid)
    state = load_state(db)
    if claimed and recips and sent == 0:
        # nobody received it (Bale outage?) → undo the claim and retry in a few minutes
        months = state.setdefault("months", {})
        for k, old in claimed.items():
            if old is None:
                months.pop(k, None)
            else:
                months[k] = old
        state["retry_after"] = (naive_now + timedelta(minutes=RETRY_AFTER_MINUTES)).isoformat()
    state["last_result"] = {
        "at": naive_now.isoformat(),
        "at_fa": f"{today_s} {now.hour:02d}:{now.minute:02d}",
        "sent": sent,
        "failed": failed,
        "recipients": len(recips),
        "reason": reason,
        "forced": forced,
        "months": [state_key(y, m) for y, m in status.missing],
    }
    save_state(db, state)
    logger.info("monthly upload alarm sent=%s failed=%s reason=%s forced=%s", sent, len(failed), reason, forced)
    return SendResult(sent=sent, failed=failed, recipients=len(recips), text=text, reason=reason)


def tick(client: Any, db: Any, *, now: datetime | None = None) -> SendResult | None:
    """Called periodically by the bot process. Never raises."""
    try:
        now = now or tehran_now()
        cfg = load_config(db)
        force_raw = db.get_setting(FORCE_KEY)
        if force_raw:
            db.clear_setting(FORCE_KEY, updated_by="scheduler")
            return send_reminder(client, db, forced=True, reason="forced", cfg=cfg, now=now)
        if not cfg.get("enabled"):
            return None
        today = jdatetime.date.fromgregorian(date=now.date())
        status = compute_status(db, cfg, today=today)
        state = load_state(db)
        if _sync_completed(status, state, now):
            save_state(db, state)
        reason = should_send(status, state, cfg, now)
        if not reason:
            return None
        if not resolve_recipients(db, cfg):
            return None
        return send_reminder(client, db, reason=reason, cfg=cfg, status=status, now=now)
    except Exception:  # noqa: BLE001
        logger.exception("monthly upload alarm tick failed")
        return None
