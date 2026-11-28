"""v1.7.20 — «🆕 تکمیل رکوردهای جدید» (bot + web share this module).

When a warehouse-stock upload adds a NEW شناسه whose 4-digit code already exists in
منبع اصلی (never 1800), the row is added automatically with what can be inferred:
  * تأمین‌کننده (پیمانکار/شرکت) from the id (characters 5–8 == '0000' → پیمانکار),
  * every column that is identical on ALL rows of the same 4-digit code (ماهیت کالا،
    اشتراکی، واحد، محل استفاده، نرخ‌ها، …) — see services.main_source.sibling_defaults.
The row is then listed here until an authorized user reviews it in «✏️ ویرایش رکورد»
(bot) or /settings/main-source/edit (web). The uploader AND owner/manager are told.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

CB_PREFIX = "scp|"  # inline: scp|<id> → open the edit flow for that record

# Columns worth asking about for a new record (blank ones are listed as «to complete»).
COMPLETION_FIELDS: tuple[str, ...] = (
    "item_nature", "unit", "usage_location", "work_order", "keyword", "priority", "origin",
    "shared", "critical_point", "casting_floor",
    "billet_renovation", "billet_patching", "bloom_renovation", "bloom_patching",
    "slab_renovation", "slab_patching",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ensure(db: Any) -> None:
    with db.connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS source_completion (
                item_id TEXT PRIMARY KEY,
                category_code TEXT,
                product_name TEXT,
                prefilled_json TEXT,
                missing_json TEXT,
                origin TEXT,
                added_by TEXT,
                added_by_name TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                done_at TEXT,
                done_by TEXT
            )"""
        )


def _blank(v: Any) -> bool:
    if v is None:
        return True
    try:
        import pandas as pd

        if pd.isna(v):
            return True
    except (TypeError, ValueError):
        pass
    return not str(v).strip()


def missing_fields(row: Mapping[str, Any]) -> list[str]:
    return [c for c in COMPLETION_FIELDS if _blank(row.get(c))]


def register(db: Any, rows: Iterable[Mapping[str, Any]], *, origin: str, by: Mapping[str, Any] | None = None,
             prefilled: Mapping[str, list[str]] | None = None) -> int:
    """Add (or re-open) pending-completion entries for newly added ids."""
    _ensure(db)
    n = 0
    with db.connect() as conn:
        for r in rows:
            iid = str(r.get("id") or "").strip()
            if not iid:
                continue
            conn.execute(
                """INSERT INTO source_completion (item_id, category_code, product_name, prefilled_json,
                       missing_json, origin, added_by, added_by_name, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                   ON CONFLICT(item_id) DO UPDATE SET status='pending', missing_json=excluded.missing_json,
                       prefilled_json=excluded.prefilled_json, origin=excluded.origin, created_at=excluded.created_at,
                       done_at=NULL, done_by=NULL""",
                (iid, str(r.get("category_code") or ""), str(r.get("product_name") or ""),
                 json.dumps((prefilled or {}).get(iid) or r.get("prefilled") or [], ensure_ascii=False),
                 json.dumps(list(r.get("missing") or missing_fields(r)), ensure_ascii=False), origin,
                 str((by or {}).get("bale_user_id") or ""), str((by or {}).get("display_name") or ""), _now()),
            )
            n += 1
    return n


def list_pending(db: Any) -> list[dict[str, Any]]:
    _ensure(db)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM source_completion WHERE status = 'pending' ORDER BY created_at, item_id"
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["prefilled"] = json.loads(d.pop("prefilled_json") or "[]")
        d["missing"] = json.loads(d.pop("missing_json") or "[]")
        out.append(d)
    return out


def mark_done(db: Any, item_id: str, *, by: Mapping[str, Any] | None = None) -> bool:
    _ensure(db)
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE source_completion SET status='done', done_at=?, done_by=? WHERE item_id=? AND status='pending'",
            (_now(), str((by or {}).get("bale_user_id") or ""), str(item_id or "").strip()),
        )
        return cur.rowcount > 0


def _labels(cols: Iterable[str]) -> str:
    from services.main_source import FIELD_LABELS_FA

    return "، ".join(FIELD_LABELS_FA.get(c, c) for c in cols)


def notification_fa(added: list[Mapping[str, Any]], *, actor: str = "", limit: int = 15) -> str:
    """Message to uploader + owner/manager after new ids were added by a stock upload."""
    if not added:
        return ""
    lines = [
        f"🆕 {len(added)} شناسهٔ جدید با کد ۴ رقمی موجود به منبع اصلی اضافه شد" + (f" — {actor}" if actor else ""),
        "تأمین‌کننده از شناسه و ستون‌هایی که در همهٔ ردیف‌های همان کد یکسان بود (مثل ماهیت کالا، اشتراکی، واحد) "
        "خودکار پر شد. لطفاً بقیهٔ اطلاعات را تکمیل کنید: «📦 منبع اصلی ← 🆕 تکمیل رکوردهای جدید» "
        "(وب: تنظیمات ← منبع اصلی ← تکمیل رکوردهای جدید).",
    ]
    for a in added[:limit]:
        line = f"• {a.get('id')} (کد {a.get('category_code') or '—'}) {str(a.get('product_name') or '')[:45]}".rstrip()
        if a.get("prefilled"):
            line += f"\n   خودکار: {_labels(a['prefilled'])}"
        miss = a.get("missing") or []
        if miss:
            line += f"\n   برای تکمیل: {_labels(miss)}"
        lines.append(line)
    if len(added) > limit:
        lines.append(f"… و {len(added) - limit} شناسهٔ دیگر")
    return "\n".join(lines)


def pending_text_fa(items: list[dict[str, Any]], *, limit: int = 20) -> str:
    if not items:
        return "رکورد جدیدی در انتظار تکمیل نیست."
    lines = [f"🆕 {len(items)} رکورد جدید منبع اصلی در انتظار تکمیل اطلاعات:"]
    for it in items[:limit]:
        line = f"• {it['item_id']} (کد {it.get('category_code') or '—'}) {str(it.get('product_name') or '')[:40]}".rstrip()
        if it.get("missing"):
            line += f"\n   خالی: {_labels(it['missing'])}"
        lines.append(line)
    if len(items) > limit:
        lines.append(f"… و {len(items) - limit} رکورد دیگر")
    lines.append("برای تکمیل، روی شناسه بزنید (هر فیلد جدا پرسیده می‌شود؛ «⏭ بدون تغییر» = همان مقدار).")
    return "\n".join(lines)


def inline_markup(items: list[dict[str, Any]], *, limit: int = 20) -> dict | None:
    from bot.bale_api import BaleClient

    rows = [[{"text": f"✏️ {it['item_id']}"[:60], "callback_data": f"{CB_PREFIX}{it['item_id']}"[:64]}]
            for it in items[:limit]]
    return BaleClient.inline_keyboard(rows) if rows else None
