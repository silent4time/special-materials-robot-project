"""«➕ افزودن رکورد» به منبع اصلی با تأیید مدیر/مالک (1405/07/25).

v1.7.20: هر تغییر منبع اصلی به‌جز ستون «موجودی» که از آپلود یک فایل ورودی می‌آید
(و هر ردیف جدید کد 1800) هم به همین صف می‌آید. نوع درخواست (``kind``):
  add            یک رکورد (فرم «➕ افزودن رکورد» نقش‌های غیر مدیر)
  add_many       چند ردیف جدید از فایل موجودی (کد 1800 یا کد ۴ رقمی تازه)
  field_updates  تغییر چند خانهٔ ردیف‌های موجود (پر کردن خالی‌ها، محل استفاده، نرخ‌ها، …)
  full_replace   جایگزینی کامل منبع اصلی توسط کاردان (فایل آماده در پوشهٔ staging)

کاربر دارای مجوز «ویرایش منبع اصلی» (services.permissions.MAIN_SOURCE_EDIT) رکورد را
ثبت می‌کند؛ اگر خودش مالک/مدیر باشد مستقیم اعمال می‌شود، وگرنه یک درخواست در انتظار
ساخته می‌شود و فقط با «✅ تایید» مالک/مدیر (دارای همان مجوز) اعمال می‌شود.
ربات و وب از همین ماژول استفاده می‌کنند.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from services import permissions as perm

CB_PREFIX = "msa|"  # inline callback: msa|<id>|ok / msa|<id>|no
PENDING, APPROVED, REJECTED = "pending", "approved", "rejected"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure(db: Any) -> None:
    with db.connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS main_source_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                requester_id TEXT NOT NULL,
                requester_name TEXT,
                record_json TEXT NOT NULL,
                allow_update INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                decided_by TEXT,
                decided_at TEXT,
                note TEXT,
                created_at TEXT NOT NULL
            )"""
        )
        cols = {r[1] for r in conn.execute("PRAGMA table_info(main_source_requests)").fetchall()}
        if "kind" not in cols:  # v1.7.20 migration (old rows = «add»)
            conn.execute("ALTER TABLE main_source_requests ADD COLUMN kind TEXT NOT NULL DEFAULT 'add'")


def is_approver(user: dict | None) -> bool:
    return bool(user) and user.get("role") in perm.ADMINS and perm.can(user, perm.MAIN_SOURCE_EDIT)


def needs_approval(user: dict | None) -> bool:
    return not is_approver(user)


def approvers(db: Any) -> list[dict]:
    return [u for u in db.list_users(active_only=True) if is_approver(u)]


KINDS = ("add", "add_many", "field_updates", "full_replace")


def submit(db: Any, user: dict, record: dict, *, allow_update: bool = False, kind: str = "add") -> int:
    if kind not in KINDS:
        raise ValueError(f"unknown request kind {kind}")
    _ensure(db)
    with db.connect() as conn:
        cur = conn.execute(
            "INSERT INTO main_source_requests (requester_id, requester_name, record_json, allow_update, status,"
            " created_at, kind) VALUES (?, ?, ?, ?, 'pending', ?, ?)",
            (str(user["bale_user_id"]), user.get("display_name") or "",
             json.dumps(record, ensure_ascii=False, default=str),
             1 if allow_update else 0, _now(), kind),
        )
        return int(cur.lastrowid)


def _row(r: Any) -> dict:
    d = dict(r)
    d["record"] = json.loads(d.pop("record_json") or "{}")
    d["kind"] = d.get("kind") or "add"
    d["text"] = request_text_fa(d)
    d["subject"] = subject_fa(d)
    return d


def get(db: Any, req_id: int) -> dict | None:
    _ensure(db)
    with db.connect() as conn:
        r = conn.execute("SELECT * FROM main_source_requests WHERE id = ?", (int(req_id),)).fetchone()
    return _row(r) if r else None


def list_pending(db: Any) -> list[dict]:
    _ensure(db)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM main_source_requests WHERE status = 'pending' ORDER BY id"
        ).fetchall()
    return [_row(r) for r in rows]


def supersede_pending(db: Any, *, kind: str, title: str) -> int:
    """Close older pending requests of the same automatic kind/title (a newer upload replaces them)."""
    n = 0
    for req in list_pending(db):
        if req.get("kind") == kind and (req.get("record") or {}).get("title") == title:
            with db.connect() as conn:
                conn.execute(
                    "UPDATE main_source_requests SET status='rejected', decided_by='system', decided_at=?, note=?"
                    " WHERE id=? AND status='pending'",
                    (_now(), "با درخواست جدیدتر جایگزین شد", int(req["id"])),
                )
            n += 1
    return n


def _decide(db: Any, req_id: int, status: str, approver: dict, note: str = "") -> None:
    with db.connect() as conn:
        conn.execute(
            "UPDATE main_source_requests SET status = ?, decided_by = ?, decided_at = ?, note = ? WHERE id = ? AND status = 'pending'",
            (status, str(approver["bale_user_id"]), _now(), note, int(req_id)),
        )


def approve(db: Any, req_id: int, approver: dict) -> tuple[dict | None, str]:
    """Apply the request (add_row). Returns (request, Persian result text)."""
    from services import main_source as ms

    if not is_approver(approver):
        return None, "فقط مالک یا مدیر (با مجوز منبع اصلی) می‌تواند تأیید کند."
    req = get(db, req_id)
    if not req:
        return None, "درخواست یافت نشد."
    if req["status"] != PENDING:
        return req, "این درخواست قبلاً بررسی شده است."
    kind = req.get("kind") or "add"
    if kind != "add":
        try:  # bulk changes: DB backup first (the source file itself is snapshotted on persist)
            import os
            import time
            from pathlib import Path

            from services.housekeeping import BACKUP_DIR, backup_db

            bdir = Path(os.getenv("NASOZ_BACKUP_DIR") or BACKUP_DIR)
            bdir.mkdir(parents=True, exist_ok=True)
            backup_db(Path(db.path), f"pre_request_{req_id}",
                      dst=bdir / f"bot_backup_{time.strftime('%Y%m%d_%H%M%S')}_pre_request_{req_id}.db")
        except Exception:  # noqa: BLE001
            pass
    try:
        if kind == "add":
            result = ms.add_row(db, req["record"], bale_user_id=approver["bale_user_id"],
                                allow_update=bool(req["allow_update"]))
            action = "به‌روز" if result.get("action") == "updated" else "اضافه"
            done = f"✅ رکورد «{result.get('id')}» {action} شد."
        elif kind == "add_many":
            res = ms.add_rows_bulk(db, req["record"].get("rows") or [], bale_user_id=approver["bale_user_id"])
            done = f"✅ {res['added']} ردیف به منبع اصلی اضافه شد" + (
                f" ({res['skipped']} ردیف چون از قبل وجود داشت کنار ماند)." if res.get("skipped") else ".")
            try:
                from services import source_completion as sc

                sc.register(db, res.get("added_rows") or [], origin="approved_request", by=approver)
            except Exception:  # noqa: BLE001
                pass
        elif kind == "field_updates":
            res = ms.apply_field_updates(db, req["record"].get("updates") or [], bale_user_id=approver["bale_user_id"])
            done = f"✅ {res['written']} خانه در منبع اصلی به‌روز شد" + (
                f" ({res['missing']} مورد پیدا نشد)." if res.get("missing") else ".")
        elif kind == "full_replace":
            res = ms.apply_staged_full_replace(db, req["record"], bale_user_id=approver["bale_user_id"])
            done = f"✅ منبع اصلی با فایل درخواست جایگزین شد ({res['rows']} ردیف)."
            if res.get("new_codes"):
                done += f"\nکدهای دستهٔ تازه ثبت شد: {'، '.join(res['new_codes'])}"
        else:
            raise ValueError(f"نوع درخواست ناشناخته: {kind}")
    except (KeyError, ValueError, FileNotFoundError) as exc:
        _decide(db, req_id, REJECTED, approver, f"خطا: {exc}")
        return get(db, req_id), f"اعمال نشد: {exc}"
    _decide(db, req_id, APPROVED, approver)
    return get(db, req_id), done


def reject(db: Any, req_id: int, approver: dict, note: str = "") -> tuple[dict | None, str]:
    if not is_approver(approver):
        return None, "فقط مالک یا مدیر (با مجوز منبع اصلی) می‌تواند رد کند."
    req = get(db, req_id)
    if not req:
        return None, "درخواست یافت نشد."
    if req["status"] != PENDING:
        return req, "این درخواست قبلاً بررسی شده است."
    _decide(db, req_id, REJECTED, approver, note)
    return get(db, req_id), "❌ درخواست رد شد."


def subject_fa(req: dict) -> str:
    """Short «for what» text used in requester notifications."""
    rec = req.get("record") or {}
    kind = req.get("kind") or "add"
    if kind == "add":
        return str(rec.get("id") or "")
    if kind == "add_many":
        return f"{len(rec.get('rows') or [])} ردیف جدید"
    if kind == "field_updates":
        return rec.get("title") or f"{len(rec.get('updates') or [])} تغییر"
    if kind == "full_replace":
        return "جایگزینی کامل منبع اصلی"
    return ""


TEXT_LIMIT = 25


def request_text_fa(req: dict) -> str:
    rec = req.get("record") or {}
    kind = req.get("kind") or "add"
    from services.main_source import FIELD_LABELS_FA

    who = f"درخواست‌دهنده: {req.get('requester_name') or req.get('requester_id')}"
    if kind == "add_many":
        rows = rec.get("rows") or []
        lines = [f"📝 درخواست افزودن ردیف‌های جدید به منبع اصلی #{req['id']} ({len(rows)} ردیف)", who]
        if rec.get("reason"):
            lines.append(str(rec["reason"]))
        for r in rows[:TEXT_LIMIT]:
            tag = " — کد 1800 (مازاد)" if str(r.get("category_code") or "") == "1800" else ""
            lines.append(f"• {r.get('id') or '—'} (کد {r.get('category_code') or '—'}) "
                         f"{str(r.get('product_name') or '')[:45]}{tag}")
        if len(rows) > TEXT_LIMIT:
            lines.append(f"… و {len(rows) - TEXT_LIMIT} ردیف دیگر")
        return "\n".join(lines)
    if kind == "field_updates":
        ups = rec.get("updates") or []
        lines = [f"📝 درخواست تغییر منبع اصلی #{req['id']} — {rec.get('title') or 'تغییر خانه‌ها'} ({len(ups)} خانه)", who]
        for u in ups[:TEXT_LIMIT]:
            lab = FIELD_LABELS_FA.get(u.get("col"), u.get("col"))
            lines.append(f"• {u.get('id')} | {lab}: {u.get('old') or '—'} → {u.get('new') or '—'}")
        if len(ups) > TEXT_LIMIT:
            lines.append(f"… و {len(ups) - TEXT_LIMIT} خانهٔ دیگر")
        return "\n".join(lines)
    if kind == "full_replace":
        lines = [f"📝 درخواست جایگزینی کامل منبع اصلی #{req['id']}", who,
                 f"ردیف‌های فایل جدید: {rec.get('rows', '—')} (منبع فعلی: {rec.get('prev_rows', '—')})"]
        if rec.get("summary"):
            lines.append(str(rec["summary"]))
        return "\n".join(lines)
    head = "جایگزینی رکورد موجود" if req.get("allow_update") else "رکورد جدید"
    lines = [f"📝 درخواست افزودن به منبع اصلی #{req['id']} ({head})", who]
    for k, v in rec.items():
        if str(v or "").strip():
            lines.append(f"• {FIELD_LABELS_FA.get(k, k)}: {v}")
    return "\n".join(lines)


def submit_and_notify(db: Any, user: dict, record: dict, *, kind: str, send=None, allow_update: bool = False) -> dict:
    """Create a request and notify every approver (owner/manager) in Bale.

    ``send(chat_id, text, markup)`` = bot client sender; None → web best-effort ``bale_send``.
    Returns the stored request (with ``notified`` count).
    """
    req_id = submit(db, user, record, allow_update=allow_update, kind=kind)
    req = get(db, req_id) or {"id": req_id}
    ids = [u["bale_user_id"] for u in approvers(db)]
    sent = 0
    if send is not None:
        for cid in ids:
            try:
                send(cid, req["text"], inline_markup(req_id))
                sent += 1
            except Exception:  # noqa: BLE001
                pass
    else:
        sent = bale_send(ids, req["text"], inline_markup(req_id))
    req["notified"] = sent
    return req


def inline_markup(req_id: int) -> dict:
    from bot.bale_api import BaleClient

    return BaleClient.inline_keyboard([[
        {"text": "✅ تایید", "callback_data": f"{CB_PREFIX}{req_id}|ok"},
        {"text": "❌ رد", "callback_data": f"{CB_PREFIX}{req_id}|no"},
    ]])


def bale_send(chat_ids: list, text: str, markup: dict | None = None) -> int:
    """Best-effort Bale notify from the web process (skips if no token)."""
    try:
        from bot.bale_api import BaleClient
        from config import BALE_BOT_TOKEN
    except Exception:  # noqa: BLE001
        return 0
    if not BALE_BOT_TOKEN.strip() or not chat_ids:
        return 0
    sent = 0
    client = BaleClient()
    try:
        for cid in chat_ids:
            try:
                client.send_message(cid, text, markup)
                sent += 1
            except Exception:  # noqa: BLE001
                pass
    finally:
        client.close()
    return sent
