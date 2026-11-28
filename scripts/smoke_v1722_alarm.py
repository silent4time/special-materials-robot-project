#!/usr/bin/env python3
"""v1.7.22 smoke (temp DB only): monthly upload alarm.

* recipients = active users with the «📤 ورود فایل‌ها» (upload) permission (+ optional extras)
* first message on Jalali day 1 of a month from `hour` (not before, not at night), listing the
  PREVIOUS month's files: مصرف ماهیانه بیلت/بلوم/اسلب + گزارش جامع تاندیش در سکوئنس
* no duplicate in the same day / after a restart (state persisted in bot_settings)
* every 24 h again — only the files still missing; stops when the month is complete
* a section that cast 0 t needs no sequence log; Bale outage → claim undone + retry later
* «ارسال همین حالا» (web flag) works; disabled → silent; status screens (bot + web) agree
"""
from __future__ import annotations

import _smoke_env  # noqa: F401,E402

import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))


def g(y: int, m: int, d: int, hh: int = 9, mm: int = 0) -> datetime:
    import jdatetime

    x = jdatetime.date(y, m, d).togregorian()
    return datetime(x.year, x.month, x.day, hh, mm)


class Client:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail = False

    def send_message(self, chat_id, text, reply_markup=None, **_k):
        if self.fail:
            raise RuntimeError("bale down")
        self.sent.append((str(chat_id), text))
        return {"message_id": len(self.sent)}

    def __getattr__(self, name):
        return lambda *a, **k: {}


def main() -> int:
    import smoke_monthly_sections as sms
    from db.models import Database
    from services import mandatory_reminders as rem
    from services import monthly_sections as msec
    from services import permissions as perm

    tmp = Path(_smoke_env.SMOKE_TMP)
    db = Database(tmp / "alarm.db")
    perm.bind(db)
    db.upsert_user("10", role="owner", display_name="مالک")
    db.upsert_user("11", role="manager", display_name="مدیر")
    db.upsert_user("12", role="responsible_officer", display_name="کاردان")
    db.upsert_user("13", role="technician", display_name="تکنسین")  # no upload permission
    db.upsert_user("14", role="contractor_rep", display_name="پیمانکار")  # no upload permission

    cfg = rem.load_config(db)
    assert cfg["enabled"] and cfg["hour"] == 9 and cfg["repeat_hours"] == 24 and cfg["window_months"] == 1
    assert {u["bale_user_id"] for u in rem.resolve_recipients(db, cfg)} == {"10", "11", "12"}
    c = Client()

    # --- day 1 of Azar 1405 (previous month = Aban): nothing before 09:00 / after 21:00
    assert rem.tick(c, db, now=g(1405, 9, 1, 8, 59)) is None and not c.sent
    assert rem.tick(c, db, now=g(1405, 9, 1, 21, 30)) is None and not c.sent
    res = rem.tick(c, db, now=g(1405, 9, 1, 9, 0))
    assert res and res.reason == "start" and res.sent == 3 and {u for u, _ in c.sent} == {"10", "11", "12"}
    t0 = c.sent[0][1]
    assert "آبان 1405" in t0 and "ماه قبل" in t0, t0
    for must in ("مصرف ماهیانه بیلت (4-13)", "مصرف ماهیانه بلوم (4-12)", "مصرف ماهیانه اسلب (4-11)",
                 "گزارش جامع تاندیش در سکوئنس", "هر ۲۴ ساعت"):
        assert must in t0, (must, t0)
    assert "📝 آمار تولید" not in t0 and "Total (4-14) لازم نیست" in t0, t0
    st = rem.load_state(db)["months"]["1405-08"]
    assert st["rounds"] == 1 and st["first_sent_at"] and st["last_sent_at"]

    # --- no duplicates: same minute / same day / "restart" (fresh calls read the persisted state)
    n = len(c.sent)
    assert rem.tick(c, db, now=g(1405, 9, 1, 9, 0)) is None
    assert rem.tick(c, db, now=g(1405, 9, 1, 15, 0)) is None
    db2 = Database(tmp / "alarm.db")  # a new process opening the same DB
    assert rem.tick(c, db2, now=g(1405, 9, 1, 20, 0)) is None and len(c.sent) == n

    # --- 24 h later → repeat with the same list; then billet + bloom monthly files arrive
    res = rem.tick(c, db, now=g(1405, 9, 2, 9, 1))
    assert res and res.reason == "repeat" and len(c.sent) == n + 3
    assert "یادآوری ۲۴ ساعتهٔ" in c.sent[-1][1] and rem.load_state(db)["months"]["1405-08"]["rounds"] == 2
    # build the three real-shaped section files, but with months mapped to Aban (month 8 absent in the
    # sample: it only has months 1-6) → store metrics directly for 1405/08
    files = {s: sms.make_section_file(tmp / f"{s}.xlsx", s) for s in ("billet", "bloom", "slab")}
    for s in ("billet", "bloom", "slab"):
        msec.register_upload(db, raw_path=files[s], user={"bale_user_id": "10"})
    # the sample files cover months 1-6; copy month 6 → 8 to emulate Aban files for those sections
    import json

    with db.connect() as conn:
        for s in ("billet", "bloom"):
            row = conn.execute("SELECT metrics_json FROM monthly_section_metrics WHERE section=? AND year=1405 AND month=6",
                               (s,)).fetchone()
            cols = [r[1] for r in conn.execute("PRAGMA table_info(monthly_section_metrics)").fetchall()]
            full = dict(zip(cols, conn.execute("SELECT * FROM monthly_section_metrics WHERE section=? AND year=1405 AND month=6",
                                               (s,)).fetchone()))
            full["month"] = 8
            conn.execute(f"INSERT OR REPLACE INTO monthly_section_metrics ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                         [full[k] for k in cols])
    assert rem.tick(c, db, now=g(1405, 9, 2, 20, 0)) is None  # < 24 h since the last round
    n = len(c.sent)
    res = rem.tick(c, db, now=g(1405, 9, 3, 9, 5))
    assert res and res.reason == "repeat" and len(c.sent) == n + 3
    t2 = c.sent[-1][1]
    assert "اسلب (4-11)" in t2 and "گزارش جامع تاندیش" in t2, t2
    assert "• 📥 مصرف ماهیانه بیلت" not in t2 and "• 📥 مصرف ماهیانه بلوم" not in t2, t2  # only what is missing
    assert "آپلودشده: مصرف ماهیانه بیلت (4-13)، مصرف ماهیانه بلوم (4-12)" in t2, t2

    # --- slab file + sequence logs for billet/slab (bloom cast 0 t in Aban → its log is not needed)
    with db.connect() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(monthly_section_metrics)").fetchall()]
        full = dict(zip(cols, conn.execute("SELECT * FROM monthly_section_metrics WHERE section='slab' AND year=1405 AND month=6").fetchone()))
        full["month"] = 8
        conn.execute(f"INSERT OR REPLACE INTO monthly_section_metrics ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                     [full[k] for k in cols])
        bl = json.loads(conn.execute("SELECT metrics_json FROM monthly_section_metrics WHERE section='bloom' AND month=8").fetchone()[0])
        bl["product"] = 0
        conn.execute("UPDATE monthly_section_metrics SET metrics_json=? WHERE section='bloom' AND month=8",
                     (json.dumps(bl),))
    status = rem.compute_status(db, rem.load_config(db), today=__import__("jdatetime").date(1405, 9, 3))
    ms = status.months[0]
    assert [i.present for i in ms.items] == [True, True, True, False], [(i.key, i.present) for i in ms.items]
    assert "بخش‌های بدون لاگ: بیلت، اسلب" in ms.items[3].detail_fa, ms.items[3].detail_fa  # bloom exempt
    base = dict(period_key="m:1405-08", period_label="آبان 1405", year=1405, month=8, sort_key="1405-08",
                bale_user_id="10", created_at_tehran="x", jalali_date="x", source="smoke")
    db.upsert_main_goal_consumption(**base, section="billet", tundish_count=5)
    assert rem.compute_status(db, rem.load_config(db), today=__import__("jdatetime").date(1405, 9, 3)).months[0].items[3].detail_fa \
        == "بخش‌های بدون لاگ: اسلب"
    n = len(c.sent)
    res = rem.tick(c, db, now=g(1405, 9, 4, 9, 10))
    assert res and "بخش‌های بدون لاگ: اسلب" in c.sent[-1][1] and "آپلودنشده:\n• 📤 گزارش جامع" in c.sent[-1][1]
    db.upsert_main_goal_consumption(**base, section="slab", tundish_count=7)
    assert rem.tick(c, db, now=g(1405, 9, 5, 9, 15)) is None  # complete → the alarm stops
    assert "completed_at" in rem.load_state(db)["months"]["1405-08"]
    n = len(c.sent)
    assert rem.tick(c, db, now=g(1405, 9, 6, 9, 15)) is None and rem.tick(c, db, now=g(1405, 9, 20, 10, 0)) is None
    assert len(c.sent) == n
    assert "هشدار بعدی: نیازی نیست" in rem.status_text(db)

    # --- next Jalali month (Dey 1 → previous = Azar): a fresh alarm cycle on day 1
    res = rem.tick(c, db, now=g(1405, 10, 1, 9, 0))
    assert res and res.reason == "start" and "آذر 1405" in c.sent[-1][1]

    # --- Bale outage: nothing delivered → claim undone, retry after 15 minutes, then delivered
    db3 = Database(tmp / "outage.db")
    perm.bind(db3)
    db3.upsert_user("10", role="owner", display_name="مالک")
    c3 = Client()
    c3.fail = True
    r = rem.tick(c3, db3, now=g(1405, 9, 1, 10, 0))
    assert r and r.sent == 0 and not rem.load_state(db3).get("months")
    assert rem.tick(c3, db3, now=g(1405, 9, 1, 10, 5)) is None  # retry_after not reached
    c3.fail = False
    r = rem.tick(c3, db3, now=g(1405, 9, 1, 10, 20))
    assert r and r.sent == 1 and c3.sent

    # --- forced «ارسال همین حالا» (web flag), outside the hours window, doesn't move the schedule
    db4 = Database(tmp / "forced.db")
    perm.bind(db4)
    db4.upsert_user("10", role="owner", display_name="مالک")
    c4 = Client()
    rem.request_force_send(db4, requested_by="10")
    r = rem.tick(c4, db4, now=g(1405, 9, 1, 3, 0))
    assert r and r.reason == "forced" and r.sent == 1 and "ارسال دستی" in c4.sent[-1][1]
    assert db4.get_setting(rem.FORCE_KEY) is None and not rem.load_state(db4).get("months")

    # --- disabled / extra recipients / validation
    cfg = rem.load_config(db4)
    rem.save_config(db4, dict(cfg, enabled=False))
    assert rem.tick(c4, db4, now=g(1405, 9, 1, 9, 0)) is None
    rem.save_config(db4, dict(cfg, enabled=True, roles=["technician"], user_ids=["14"]))
    db4.upsert_user("13", role="technician", display_name="تکنسین")
    db4.upsert_user("14", role="contractor_rep", display_name="پیمانکار")
    assert {u["bale_user_id"] for u in rem.resolve_recipients(db4, rem.load_config(db4))} == {"10", "13", "14"}
    clean, errors = rem.validate_numbers({"hour": "99", "repeat_hours": "0"})
    assert len(errors) == 2 and not clean
    clean, errors = rem.validate_numbers({"hour": "10", "hour_end": "9"})
    assert errors
    assert rem.normalize_config({"hour": 22, "hour_end": 3})["hour_end"] == 23

    print("OK monthly upload alarm (schedule, dedupe, repeat, completion, outage, forced, recipients)")

    # --- bot + web status parity
    from fastapi.testclient import TestClient

    import web.deps as deps
    from smoke_phase1 import FakeClient, _btns
    from bot import keyboards as kb
    from bot.handlers import BotApp
    from web.app import create_app

    fc = FakeClient()
    app_bot = BotApp(fc, db)

    def send(uid, text):
        n0 = len(fc.sent)
        app_bot.handle_message({"from": {"id": int(uid), "first_name": "x"}, "chat": {"id": int(uid)}, "text": text})
        return fc.sent[n0:]

    out = send(10, kb.BTN_BOT_SETTINGS)
    assert kb.BTN_SET_REMINDERS in _btns(out[-1][2])
    out = send(10, kb.BTN_SET_REMINDERS)
    bot_txt = out[-1][1]
    for must in ("هشدار ماهانهٔ آپلود فایل‌ها", "آبان 1405", "اسلب (4-11)", "هشدار بعدی",
                 "دریافت‌کنندگان فعلی", "اولین هشدار: 1405/09/01 09:00", "دفعات: 4"):
        assert must in bot_txt, (must, bot_txt)
    assert send(13, kb.BTN_SET_REMINDERS)  # technician → denied message, no status
    deps._db = db
    app = create_app()
    app.dependency_overrides[deps.current_user_optional] = lambda: db.get_user(app.state._uid)
    app.state._uid = "10"
    cl = TestClient(app)
    r = cl.get("/settings/reminders")
    assert r.status_code == 200 and "هشدار ماهانهٔ آپلود فایل‌ها" in r.text and "آپلود شده" in r.text
    assert "گزارش جامع تاندیش در سکوئنس" in r.text and "هشدار بعدی" in r.text and "اولین هشدار" in r.text
    app.state._uid = "13"
    assert cl.get("/settings/reminders").status_code == 403
    print("OK status screens (bot + web)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
