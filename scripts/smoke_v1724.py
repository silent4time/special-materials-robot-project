#!/usr/bin/env python3
"""v1.7.24 — ارسال پشتیبان شبانه: یک مالکِ غیرقابل‌دسترس (۴۰۴ بله، مثل حساب آزمون ۸۸۰۱) نباید
ارسال به بقیهٔ مالک‌ها را بشکند یا تیک شبانه را با خطا تمام کند؛ باید شفاف گزارش شود."""
from __future__ import annotations

import _smoke_env  # noqa: F401,E402

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class Gone(Exception):
    pass


class FC:
    """Fake Bale client: chats in `dead` answer like Bale does for an unknown chat (404 on every call)."""

    def __init__(self, dead=()):
        self.dead = {str(d) for d in dead}
        self.msgs, self.docs = [], []

    def send_message(self, chat_id, text, reply_markup=None, **_k):
        if str(chat_id) in self.dead:
            raise Gone("Bale API sendMessage failed: Client error '404 Not Found'")
        self.msgs.append((str(chat_id), text)); return {"ok": True}

    def send_document(self, chat_id, path, caption=None):
        if str(chat_id) in self.dead:
            raise Gone("Bale API sendDocument failed: Client error '404 Not Found'")
        self.docs.append((str(chat_id), Path(path).name, caption)); return {"ok": True}


def main() -> int:
    from bot.jalali import TEHRAN
    from db.models import Database
    from services import backup as bk
    from services import permissions as perm

    tmp = Path(_smoke_env.SMOKE_TMP)
    paths = bk.Paths(db=tmp / "g.db", uploads=tmp / "uploads", assets=tmp / "assets", backups=tmp / "backups", env=tmp / ".env")
    bk.DEFAULTS.update(db=paths.db, uploads=paths.uploads, assets=paths.assets, backups=paths.backups, env=paths.env)
    paths.uploads.mkdir(parents=True, exist_ok=True); paths.assets.mkdir(parents=True, exist_ok=True)
    paths.env.write_text("BALE_BOT_TOKEN=x\nWEB_PORT=8000\n")
    db = Database(paths.db)
    perm.bind(db)
    # the real owner is listed FIRST, the unreachable test owner after it (as on the live server),
    # then a second reachable owner AFTER the dead one — it must still get the file.
    db.upsert_user("701", "owner", display_name="مالک واقعی")
    db.upsert_user("8801", "owner", display_name="مالک آزمون")
    db.upsert_user("703", "owner", display_name="مالک دوم")
    db.upsert_user("704", "manager", display_name="مدیر")
    assert sorted(u["bale_user_id"] for u in bk.owner_recipients(db)) == ["701", "703", "8801"]

    # 1) send_to_chat / deliver never raise on an unreachable chat
    z = bk.create_backup(bk.MANUAL, paths=paths, actor="t")
    dead = FC(dead=["8801"])
    assert bk.send_to_chat(dead, "8801", z, caption="x") is False
    assert bk.deliver(dead, "8801", z, caption="x") == "failed"
    assert bk.deliver(dead, "701", z, caption="x") == "file"
    big = bk.BALE_MAX_UPLOAD
    bk.BALE_MAX_UPLOAD = 1
    assert bk.deliver(dead, "701", z, caption="x") == "notice" and "/settings/backups" in dead.msgs[-1][1]
    assert bk.deliver(dead, "8801", z, caption="x") == "failed"  # too big + unreachable
    bk.BALE_MAX_UPLOAD = big
    print("OK deliver never raises")

    # 2) nightly tick with a dead owner in the middle
    fc = FC(dead=["8801"])
    name = bk.nightly_tick(fc, db, paths=paths, now=datetime(2026, 12, 12, 2, 0, 30, tzinfo=TEHRAN))
    assert name, "tick must finish normally"
    assert {d[0] for d in fc.docs} == {"701", "703"}, fc.docs  # both reachable owners got the file
    st = db.get_setting(bk.S_LAST_AUTO_STATUS)
    assert st.startswith("✅") and "مالک آزمون (8801)" in st, st
    assert db.get_setting(bk.S_LAST_AUTO_DAY) == "2026-12-12"
    warned = {m[0] for m in fc.msgs if "مالک آزمون (8801)" in m[1]}
    assert warned == {"701", "703"}, fc.msgs  # reachable owners are told who was skipped
    assert not any(m[0] == "704" for m in fc.msgs) and not any(d[0] == "704" for d in fc.docs)  # owner only
    assert "مالک آزمون (8801)" in bk.last_auto_status_fa(db)
    print("OK nightly isolates the unreachable owner")

    # 3) everything reachable → plain success status, no warning
    db.deactivate_user("8801")
    fc2 = FC(dead=["8801"])
    name2 = bk.nightly_tick(fc2, db, paths=paths, now=datetime(2026, 12, 13, 2, 5, tzinfo=TEHRAN))
    assert name2 and {d[0] for d in fc2.docs} == {"701", "703"} and fc2.msgs == [], (fc2.docs, fc2.msgs)
    st2 = db.get_setting(bk.S_LAST_AUTO_STATUS)
    assert st2.startswith("✅") and "⚠" not in st2, st2
    print("OK deactivated test owner → clean status")
    print("smoke_v1724 OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
