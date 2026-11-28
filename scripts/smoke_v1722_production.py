#!/usr/bin/env python3
"""v1.7.22 smoke (temp DB only): manual «📝 آمار تولید» removed, production derived from the
three per-section monthly files; the Total (4-14)/mixed monthly upload is rejected.

Derivation checks (every consumer of main_goal_production):
  per-section tons, total tons, melts (Σ NO. HEAT), completeness/status table, heat cross-check,
  history model (target/forecast scenarios), free-text production answers (bot + web assistant),
  legacy rows as the fallback for months without section files, stored Total data still viewable.
"""
from __future__ import annotations

import _smoke_env  # noqa: F401,E402

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

PRODUCT = [25139, 82456, 184207, 124663, 113202, 102358]  # real Total sample months 1-6


def main() -> int:
    import smoke_monthly_sections as sms
    from fastapi.testclient import TestClient

    import web.deps as deps
    from smoke_phase1 import FakeClient, _btns
    from bot import keyboards as kb
    from bot.handlers import BotApp
    from config import UPLOAD_DIR
    from db.models import Database
    from services import file_guides, file_upload
    from services import main_goal_history as mgh
    from services import main_goal_persist as mgp
    from services import monthly_sections as msec
    from services import permissions as perm
    from services import production_answer as pa
    from services import production_manual as pm
    from web.app import create_app

    tmp = Path(_smoke_env.SMOKE_TMP)
    db = Database(tmp / "prod.db")
    perm.bind(db)
    db.upsert_user("901", role="owner", display_name="مالک")
    db.upsert_user("902", role="technician", display_name="تکنسین")
    owner = db.get_user("901")

    # ---------------------------------------------------------------- 1) the entry is gone
    assert not (ROOT / "bot/production_stats_flow.py").exists()
    assert not (ROOT / "web/routers/production_stats.py").exists()
    assert not (ROOT / "web/templates/production_stats.html").exists()
    for name in ("BTN_PS_NEW", "BTN_PS_FIELDS", "BTN_PRODUCTION_PHOTOS", "BTN_MG_INPUT_PROD", "BTN_MG_INPUT_CORRECT"):
        assert not hasattr(kb, name), name
    for fn in ("production_stats_menu", "production_stats_entry_menu", "production_stats_field_menu"):
        assert not hasattr(kb, fn), fn
    assert kb.BTN_PRODUCTION_STATS not in _btns(kb.upload_files_menu(owner))
    assert kb.BTN_PRODUCTION_STATS not in _btns(kb.main_goal_inputs_menu())
    assert "mg_production_stats" not in file_guides.TITLES and "mg_production_stats" not in file_guides.MAIN_INPUTS
    assert "📝 آمار تولید" not in file_guides.GENERAL_FA
    assert file_guides.guide_text("mg_production_stats") == file_guides.guide_text("monthly_consumption")
    assert "ورود دستی" in file_guides.guide_text("monthly_consumption") or "NO. HEAT" in file_guides.guide_text("monthly_consumption")

    # ---------------------------------------------------------------- 2) section files → production
    files = {s: sms.make_section_file(tmp / f"{s}_f.xlsx", s) for s in ("billet", "bloom", "slab")}
    for s in ("billet", "bloom"):
        msec.register_upload(db, raw_path=files[s], user=owner)
    assert db.get_main_goal_production_by_key("m:1405-01") is None  # a section file is still missing
    miss = mgp._missing_parts(db, "m:1405-01")
    assert "مصرف ماهیانه اسلب" in miss and not any(m == "آمار تولید" for m in miss), miss
    assert not any(r["complete"] for r in mgp.month_completeness(db))
    msec.register_upload(db, raw_path=files["slab"], user=owner)
    tot = {s: msec.metrics(db, s) for s in ("billet", "bloom", "slab")}
    for i, mo in enumerate(range(1, 7)):
        key = f"m:1405-{mo:02d}"
        row = db.get_main_goal_production_by_key(key)
        assert row and row["tonnage_source"] == "monthly_sections" and row["source_status"] == "valid", row
        for s in ("billet", "bloom", "slab"):
            assert abs(row[f"{s}_tons"] - tot[s][(1405, mo)]["product"]) < 1e-9, (mo, s)
        assert abs(row["total_tons"] - PRODUCT[i]) < 1e-9, (mo, row["total_tons"])  # Σ sections == plant Total
        heat_sum = sum(tot[s][(1405, mo)]["heat"] for s in tot)
        assert row["melt_count"] == heat_sum and row.get("melts_source") == "monthly_sections", (mo, row.get("melt_count"))
        assert db.get_main_goal_production_by_key(key, raw=True) is None  # nothing was typed in
    prod_keys = {r["period_key"] for r in db.list_main_goal_production()}
    assert {f"m:1405-{m:02d}" for m in range(1, 7)} <= prod_keys
    comp = {r["period_key"]: r for r in mgp.month_completeness(db)}
    assert comp["m:1405-03"]["has_production"] and comp["m:1405-03"]["missing"] == [
        "مصرف تاندیش بیلت", "مصرف تاندیش بلوم", "مصرف تاندیش اسلب"], comp["m:1405-03"]["missing"]

    # sequence logs (tundish counts + melts) complete the months → history model + scenarios work
    for mo in range(1, 7):
        base = dict(period_key=f"m:1405-{mo:02d}", period_label=f"m{mo}", year=1405, month=mo,
                    sort_key=f"1405-{mo:02d}", bale_user_id="901", created_at_tehran="x", jalali_date="x", source="smoke")
        for s in ("billet", "bloom", "slab"):
            db.upsert_main_goal_consumption(**base, section=s, tundish_count=10 + mo,
                                            melt_count=tot[s][(1405, mo)]["heat"] * 1.01)
    assert all(r["complete"] for r in mgp.month_completeness(db) if r["period_key"].startswith("m:1405-0"))
    hc = mgp.heat_check(db, "m:1405-03")
    assert hc and abs(hc["prod"] - sum(tot[s][(1405, 3)]["heat"] for s in tot)) < 1e-9 and not hc["alert"], hc
    months = mgp.load_history_from_db(db)
    assert len(months) == 6 and [round(m.production.total_tons) for m in months] == PRODUCT, \
        [m.production.total_tons for m in months]
    model = mgh.build_history_model(months)
    fc = mgh.scenario_forecast(model, 3)
    assert fc.ok, fc.error_fa
    tg = mgh.scenario_target(model, {"billet": 10000.0}, period_text="۳ ماه")
    assert tg.ok, tg.error_fa

    # ---------------------------------------------------------------- 3) production questions
    q = pa.parse("تولید فروردین ۱۴۰۵ چقدر بود؟")
    assert q and q.months == [(1405, 1)] and q.section is None
    assert pa.parse("برای ده تن تولید شمش بیلت چقدر مواد لازم است؟") is None  # target-tonnage question
    assert pa.parse("شهریور چند تا تاندیش اسلب زدیم؟") is None and pa.parse("موجودی شرود چقدر است") is None
    text, ok, facts = pa.answer(db, q)
    assert ok and "از فایل‌های مصرف ماهیانهٔ بخش‌ها" in text and "۲۵,۱۳۹ تن" in text, text
    qs = pa.parse("تناژ تولید بیلت اردیبهشت 1405")
    text, ok, facts = pa.answer(db, qs)
    assert ok and facts["1405-02"]["billet"] == tot["billet"][(1405, 2)]["product"] and "بلوم" not in text, text
    q = pa.parse("تولید ماه گذشته چقدر بود")  # current real Jalali month has no data → says so, no invention
    text, ok, _ = pa.answer(db, q)
    assert not ok and "ثبت نشده" in text and "ماه‌های دارای آمار" in text, text
    # legacy manual row = fallback for a month without section files (old data stays readable)
    kg = {k: 1_000_000.0 for k, _l, _s in pm.FIELDS}
    pm.store(db, pm.ManualProduction(year=1404, month=12, kg=kg, melts=100), user=owner, source="legacy")
    text, ok, facts = pa.answer(db, pa.parse("تولید اسفند ۱۴۰۴ چقدر بود"))
    assert ok and "آمار تولید ثبت‌شدهٔ قبلی" in text and facts["1404-12"]["total"] == 5000.0, text
    assert db.get_main_goal_production_by_key("m:1404-12", raw=True)["melt_count"] == 100

    # bot free text (assistant off) + permission
    client = FakeClient()
    app_bot = BotApp(client, db)

    def send(uid, text=None, **extra):
        n = len(client.sent)
        msg = {"from": {"id": int(uid), "first_name": "x"}, "chat": {"id": int(uid)}, **extra}
        if text is not None:
            msg["text"] = text
        app_bot.handle_message(msg)
        return client.sent[n:]

    out = send(901, "تولید تیر ۱۴۰۵ چقدر بود؟")
    assert "۱۲۴,۶۶۳ تن" in out[-1][1], out[-1][1]
    out = send(901, kb.BTN_PRODUCTION_STATS)  # an old cached keyboard button
    assert "حذف شد" in out[-1][1] and "NO. HEAT" in out[-1][1], out[-1][1]
    assert "تولید تیر" not in (send(902, "تولید تیر ۱۴۰۵ چقدر بود؟") or [("", "")])[-1][1]

    # 🤖 assistant (and the web assistant page with the assistant OFF) answer from the same source
    from services import assistant_brain as ab

    ans = ab.answer(db, owner, "تولید مرداد ۱۴۰۵ چقدر بود", channel="web", use_llm=False)
    assert ans.intent.name == ab.I_PRODUCTION and ans.ok and "۱۱۳,۲۰۲ تن" in ans.text, ans.text
    deps._db = db
    app_a = create_app()
    app_a.dependency_overrides[deps.current_user_optional] = lambda: db.get_user("901")
    r = TestClient(app_a).post("/assistant/ask", data={"q": "تولید مهر ۱۴۰۵ چقدر بود"})
    assert r.status_code == 200 and "آمار تولید" in r.text, r.text[:300]

    # ---------------------------------------------------------------- 4) Total / mixed upload rejected
    session = db.get_or_create_session("901")
    dest_dir = UPLOAD_DIR / "901" / str(session["id"])
    dest_dir.mkdir(parents=True, exist_ok=True)

    def upload(src: Path):
        dst = dest_dir / "monthly_consumption.xlsx"
        shutil.copy2(src, dst)
        return file_upload.process_upload(db, owner, dst, "monthly_consumption", session=session,
                                          upload_origin="upload", actor_fa="مالک")

    before = {s: dict(msec.metrics(db, s)) for s in ("billet", "bloom", "slab", "total")}
    ext_before = db.get_latest_extracted_any("monthly_consumption")
    mixed = sms.make_section_file(tmp / "slab_mixed_u.xlsx", "slab", keep_all_detail=True)
    hdr = sms.make_section_file(tmp / "billet_total_hdr_u.xlsx", "billet", header="TOTAL")
    for bad in (sms.SAMPLE, mixed, hdr):
        out = upload(bad)
        assert not out.ok and out.kind == "monthly_total", (bad.name, out.kind, out.text)
        assert "Total" in out.text and "پذیرفته نشد" in out.text and "4-13" in out.text and "چیزی ذخیره نشد" in out.text
        assert not (dest_dir / "monthly_consumption.xlsx").exists()
    assert {s: dict(msec.metrics(db, s)) for s in ("billet", "bloom", "slab", "total")} == before
    assert db.get_latest_extracted_any("monthly_consumption") == ext_before  # nothing stored
    ok_out = upload(files["billet"])
    assert ok_out.ok and ok_out.monthly_sections["section"] == "billet", ok_out.text
    # bot dialog shows the same message
    client.download_file = lambda fid, dest: shutil.copy(sms.SAMPLE, dest)
    send(901, kb.BTN_UPLOAD_MENU)
    send(901, kb.BTN_MONTHLY)
    out = send(901, document={"file_id": "T1", "file_name": "Total 4-14.xlsx"})
    assert any("Total" in o[1] and "پذیرفته نشد" in o[1] for o in out), [o[1][:120] for o in out]
    # web shows the same message
    deps._db = db
    app = create_app()
    app.dependency_overrides[deps.current_user_optional] = lambda: db.get_user("901")
    cl = TestClient(app)
    r = cl.post("/files/monthly", files={"file": ("total.xlsx", sms.SAMPLE.read_bytes(), "application/octet-stream")})
    assert r.status_code == 400 and "پذیرفته نشد" in r.text and "4-13" in r.text
    r = cl.get("/reports/main-goal/production-stats", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/reports/main-goal")
    assert cl.post("/reports/main-goal/production-stats", data={}).status_code in (404, 405)
    r = cl.get("/files")
    assert r.status_code == 200 and "production-stats" not in r.text and "ورود دستی «آمار تولید» حذف شد" in r.text
    r = cl.get("/reports/main-goal")
    assert r.status_code == 200 and "production-stats" not in r.text

    # previously uploaded Total data stays viewable (fallback for months without section files)
    db_old = Database(tmp / "oldtotal.db")
    res = msec.register_upload(db_old, raw_path=sms.SAMPLE)  # as stored by v1.7.20/21
    assert res["section"] == "total"
    dash = msec.dashboard(db_old, msec.ALL, (1405, 1), (1405, 6))
    assert dash and not dash["empty"] and any("Total" in w for w in dash["warnings"])
    # Σ of the three section files == the Total file for every quantity and recomputed ratio
    d3 = msec.dashboard(db, msec.ALL, (1405, 1), (1405, 6))
    d1 = {r["key"]: r for r in dash["rows"] if r["key"]}
    d2 = {r["key"]: r for r in d3["rows"] if r["key"]}
    for k in ("tundish", "heat", "product", "coating", "castable", "brick", "special_brick", "heat_per_tundish",
              "coating_kg_ton", "castable_kg_ton", "special_kg_ton", "total_kg_ton"):
        for a, b in zip(d1[k]["values"], d2[k]["values"]):
            assert abs((a or 0) - (b or 0)) < 0.0015, (k, a, b)
    print("OK production derived from section files; manual entry removed; Total/mixed rejected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
