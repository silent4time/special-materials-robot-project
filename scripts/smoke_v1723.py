#!/usr/bin/env python3
"""v1.7.23 smoke (temp DB only).

1. E-4B2D5D / E-9FAD7B: «خلاصه مصرف ماهیانه» with a long range label (e.g. «از ابتدای سال» +
   basis note) used to build a > 255-byte file name → OSError 36. Names are now capped in
   bytes (``services.file_names``) and the bot file name uses only «بازه + بخش»; all four
   choices (بیلت/بلوم/اسلب/مجموع بخش‌ها) × several ranges are built through the bot.
2. multi-file / multi-year monthly upload (bot + web): 3 sections × 2 years, one .zip, the
   Total file refused, a non-xlsx refused, oldest year processed first, per-file summary,
   coverage table, pending kept until «✅ پایان آپلود مصرف ماهیانه».
3. «روش پایش انبار» critical items (formula of system-payesh-anbar-nasoz-tandish v1.1.0):
   engine numbers, every setting (bot + web), draft/approve archive, files, permissions.
"""
from __future__ import annotations

import _smoke_env  # noqa: F401,E402

import math
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import pandas as pd  # noqa: E402


class FakeClient:
    def __init__(self) -> None:
        self.msgs: list[tuple] = []
        self.docs: list[str] = []
        self.files: dict[str, Path] = {}

    def send_message(self, chat_id, text, reply_markup=None, **_kw):
        self.msgs.append((str(chat_id), text, reply_markup))
        return {"ok": True, "message_id": len(self.msgs)}

    def send_document(self, chat_id, path, *a, **k):
        self.docs.append(str(path))
        return {"ok": True}

    def download_file(self, fid, dest):
        return Path(shutil.copy2(self.files[fid], dest))

    def __getattr__(self, name):
        return lambda *a, **k: {"ok": True}


def year_copy(src: Path, dst: Path, year: int) -> Path:
    """Same section file, shifted to another Jalali year (detail dates + header label)."""
    from openpyxl import load_workbook

    wb = load_workbook(src)
    det = wb["ریز اطلاعات"]
    head = [c.value for c in det[1]]
    from services.monthly_sections import _norm_fa

    dcol = next(i for i, h in enumerate(head) if _norm_fa(h) == "تاریخ") + 1
    for r in range(2, det.max_row + 1):
        v = det.cell(row=r, column=dcol).value
        if v and len(str(int(v))) == 8:
            det.cell(row=r, column=dcol).value = int(str(year) + str(int(v))[4:])
    ws = wb["مصرف"]
    f3 = ws["F3"].value
    if f3 and not str(f3).startswith("="):
        ws["F3"] = str(f3)[:-2] + str(year)[-2:]
    sh = wb["Sheet1"]
    for r in range(max(1, sh.max_row - 40), sh.max_row + 1):
        a = sh.cell(row=r, column=1).value
        if isinstance(a, str) and "-" in a:
            sh.cell(row=r, column=1).value = a[:-2] + str(year)[-2:]
    wb.save(dst)
    return dst


def test_file_names(tmp: Path) -> None:
    from services.file_names import MAX_STEM_BYTES, fa_stem, fit_name

    long_label = ("از فروردین 1405 تا آذر 1405 (مبنا: ۹ ماه فروردین تا آذر ۱۴۰۵ (۲۷۶ روز)؛ آخرین ماه‌های دارای داده؛ "
                  "درخواست: از ابتدای سال) — مجموع بخش‌ها") * 3
    stem = fa_stem("خلاصه مصرفی ماهیانه", long_label)
    assert len(stem.encode("utf-8")) <= MAX_STEM_BYTES, len(stem.encode("utf-8"))
    assert stem.startswith("خلاصه_مصرفی_ماهیانه") and stem[-10:].count("-") == 2, stem
    assert "؛" not in stem
    p = fit_name(tmp / ("ب" * 300 + ".xlsx"))
    assert len(p.name.encode("utf-8")) <= 240 and p.suffix == ".xlsx"
    p.write_bytes(b"x")  # the OS accepts it
    assert fa_stem("گزارش", "مهر 1405", dated=False) == "گزارش_مهر_1405"
    print("OK file names (byte cap)")


def main() -> int:  # noqa: C901
    from openpyxl import load_workbook

    from bot import handlers as handlers_mod
    from bot import keyboards as kb
    from db.models import Database
    from services import monthly_batch as mb
    from services import monthly_sections as msec
    from services import permissions as perm
    from smoke_monthly_sections import SAMPLE, make_section_file

    tmp = Path(_smoke_env.SMOKE_TMP)
    test_file_names(tmp)

    db = Database(tmp / "v1723.db")
    perm.bind(db)
    db.upsert_user("901", role="owner", display_name="مالک")
    db.upsert_user("902", role="technician", display_name="تکنسین")
    db.upsert_user("903", role="manager", display_name="مدیر")
    owner = db.get_user("901")

    src = tmp / "src"
    src.mkdir()
    f1405 = {s: make_section_file(src / f"{s}_1405.xlsx", s) for s in msec.SECTIONS}
    f1404 = {s: year_copy(f1405[s], src / f"{s}_1404.xlsx", 1404) for s in msec.SECTIONS}
    for s in msec.SECTIONS:
        d = mb.peek(f1404[s])
        assert d["section"] == s and d["year"] == 1404, d

    client = FakeClient()
    app = handlers_mod.BotApp(client, db)
    if getattr(app, "bg", None) is not None:
        app.bg.executor = None
    app.auto_output_format = "all"
    msg = {"chat": {"id": 901}, "from": {"id": 901, "first_name": "مالک"}, "text": ""}

    # ---------------- 2) multi-file upload through the bot
    app.handle_message(dict(msg, text=kb.BTN_UPLOAD_FILES)) if hasattr(kb, "BTN_UPLOAD_FILES") else None
    app.on_pick_file_type(dict(msg), "monthly_consumption", return_menu="upload")
    assert "چند فایل" in client.msgs[-1][1] and kb.BTN_MONTHLY_BATCH_DONE in kb.keyboard_texts(client.msgs[-1][2])
    # newest year first, one by one (bot must still store 1405 as the newest)
    for i, s in enumerate(msec.SECTIONS):
        client.files[f"n{i}"] = f1405[s]
        app.on_document(dict(msg, document={"file_id": f"n{i}", "file_name": f"{s}_1405.xlsx"}))
        assert f"✅ {s}_1405.xlsx" in client.msgs[-1][1] and "فایل بعدی" in client.msgs[-1][1], client.msgs[-1][1]
        assert db.get_or_create_session("901").get("pending_file_type") == "monthly_consumption"
    # older year as one .zip (3 files + a junk member)
    zpath = tmp / "older_years.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        for s in ("slab", "billet", "bloom"):
            zf.write(f1404[s], f"1404/{s}_1404.xlsx")
        zf.writestr("readme.txt", "x")
        zf.writestr("__MACOSX/._x.xlsx", "x")
    client.files["z"] = zpath
    app.on_document(dict(msg, document={"file_id": "z", "file_name": "older_years.zip"}))
    zt = client.msgs[-1][1]
    for s in ("billet", "bloom", "slab"):
        assert f"older_years.zip ← {s}_1404.xlsx" in zt, zt
    assert "readme.txt" in zt and "⛔" in zt and "__MACOSX" not in zt, zt
    # Total file → refused, others kept
    client.files["t"] = SAMPLE
    app.on_document(dict(msg, document={"file_id": "t", "file_name": "total_4-14.xlsx"}))
    assert "⛔ total_4-14.xlsx" in client.msgs[-1][1] and "Total" in client.msgs[-1][1], client.msgs[-1][1]
    # wrong type → message, still waiting
    app.on_document(dict(msg, document={"file_id": "t", "file_name": "photo.jpg"}))
    assert ".zip" in client.msgs[-1][1] and db.get_or_create_session("901").get("pending_file_type") == "monthly_consumption"
    app.handle_message(dict(msg, text=kb.BTN_MONTHLY_BATCH_DONE))
    summ = client.msgs[-1][1]
    assert "فایل‌ها: ۸ | ثبت‌شده: ۶ | ردشده/خطا: ۲" in summ, summ
    assert "• ۱۴۰۴: بیلت ✅ | بلوم ✅ | اسلب ✅" in summ and "• ۱۴۰۵: بیلت ✅ | بلوم ✅ | اسلب ✅" in summ, summ
    assert not db.get_or_create_session("901").get("pending_file_type")
    with db.connect() as conn:
        rows = conn.execute("SELECT section, year, report_month FROM monthly_section_files ORDER BY year, section").fetchall()
        nmet = conn.execute("SELECT COUNT(*) FROM monthly_section_metrics").fetchone()[0]
    assert [(r[0], r[1]) for r in rows] == [(s, y) for y in (1404, 1405) for s in sorted(msec.SECTIONS)], rows
    assert nmet == 6 * 6, nmet
    m04 = msec.metrics(db, "slab")[(1404, 1)]
    m05 = msec.metrics(db, "slab")[(1405, 1)]
    assert m04["product"] == m05["product"] and m04["product"] > 0  # same numbers, other year
    # «مجموع بخش‌ها» over two years
    dash = msec.dashboard(db, msec.ALL, (1404, 1), (1405, 6))
    assert dash and not dash["empty"] and len(dash["col_labels"]) == 12, dash.get("col_labels")
    # done without files
    app.on_pick_file_type(dict(msg), "monthly_consumption", return_menu="upload")
    app.handle_message(dict(msg, text=kb.BTN_MONTHLY_BATCH_DONE))
    assert "هنوز فایلی" in client.msgs[-1][1]
    # cancel after a file → files kept + summary
    app.on_pick_file_type(dict(msg), "monthly_consumption", return_menu="upload")
    client.files["c1"] = f1405["slab"]
    app.on_document(dict(msg, document={"file_id": "c1", "file_name": "slab_again.xlsx"}))
    app.handle_message(dict(msg, text=kb.BTN_CANCEL))
    assert "ذخیره ماندند" in client.msgs[-1][1] and "slab_again.xlsx" in client.msgs[-1][1], client.msgs[-1][1]
    # background pool (as in production): files queue per user, done waits for them
    app.bg.enable(1)
    app.on_pick_file_type(dict(msg), "monthly_consumption", return_menu="upload")
    for i, s in enumerate(("slab", "bloom")):
        client.files[f"bg{i}"] = f1405[s]
        app.handle_update({"update_id": 9000 + i, "message": dict(msg, message_id=900 + i,
                           document={"file_id": f"bg{i}", "file_name": f"bg_{s}.xlsx"})})
    app.handle_update({"update_id": 9010, "message": dict(msg, message_id=910, text=kb.BTN_MONTHLY_BATCH_DONE)})
    import time as _t

    for _ in range(600):
        if not app.bg.busy("901"):
            break
        _t.sleep(0.2)
    texts = [m[1] for m in client.msgs[-8:]]
    assert any("⏳ «bg_slab.xlsx» دریافت شد" in t for t in texts), texts
    assert "فایل‌ها: ۲ | ثبت‌شده: ۲" in client.msgs[-1][1], client.msgs[-1][1]
    app.bg.shutdown()
    # technician cannot upload
    app.on_pick_file_type({"chat": {"id": 902}, "from": {"id": 902}}, "monthly_consumption", return_menu="upload")
    assert db.get_or_create_session("902").get("pending_file_type") is None
    print("OK bot multi-file / multi-year monthly upload")

    # ---------------- 1) monthly summary with the long label, 4 choices × ranges (bot)
    basis = "مبنا: ۹ ماه فروردین تا آذر ۱۴۰۵ (۲۷۶ روز)؛ آخرین ماه‌های دارای داده؛ درخواست: از ابتدای سال"
    for choice in ("billet", "bloom", "slab", "all"):
        for s_, e_ in (((1405, 1), (1405, 9)), ((1405, 1), (1405, 3)), ((1404, 1), (1405, 9))):
            app._msum_choice["901"] = choice
            n0 = len(client.docs)
            app._run_month_ranged_report(dict(msg), owner, "monthly_summary", s_, e_, basis_note=basis)
            new = client.docs[n0:]
            assert len(new) >= 2, (choice, s_, e_, client.msgs[-1][1])
            for pth in new:
                assert len(Path(pth).name.encode("utf-8")) <= 240, pth
            assert "خطا" not in client.msgs[-1][1], client.msgs[-1][1]
    print("OK monthly summary 4 choices × 3 ranges (long label)")

    # ---------------- web multi upload
    from fastapi.testclient import TestClient

    import web.deps as deps
    from web.app import create_app

    deps._db = db
    wapp = create_app()
    wapp.dependency_overrides[deps.current_user_optional] = lambda: db.get_user(wapp.state._uid)
    wapp.state._uid = "903"
    cl = TestClient(wapp)
    r = cl.get("/files")
    assert r.status_code == 200 and 'multiple' in r.text and '.xlsx,.zip' in r.text
    up = [("file", (f"{s}_1404.xlsx", f1404[s].read_bytes(), "application/octet-stream")) for s in msec.SECTIONS]
    up.append(("file", ("older.zip", zpath.read_bytes(), "application/zip")))
    up.append(("file", ("total.xlsx", SAMPLE.read_bytes(), "application/octet-stream")))
    def settle(r):
        """Slow machines: the batch outlives the in-request wait → poll the progress page."""
        import time as _t2

        if r.status_code != 303:
            return r
        loc = r.headers["location"]
        page = cl.get(loc)
        for _ in range(1200):
            if "ادامه دارد" not in page.text:
                return page
            _t2.sleep(0.5)
            page = cl.get(loc)
        raise AssertionError("monthly job did not finish")

    r = settle(cl.post("/files/monthly", files=up, follow_redirects=False))
    assert r.status_code == 200, r.text[:500]
    assert "۶ فایل از ۸ ثبت شد" in r.text and "older.zip ← slab_1404.xlsx" in r.text and "⛔" in r.text, r.text[-3000:]
    r = settle(cl.post("/files/monthly", files=[("file", ("total.xlsx", SAMPLE.read_bytes(), "application/octet-stream"))],
                       follow_redirects=False))
    assert r.status_code == 400 and "Total" in r.text
    # long batch → progress page (auto refresh) → result
    import time as _t

    import web.routers.files as wfiles

    wfiles._MONTHLY_WAIT_S = 0.0
    r = cl.post("/files/monthly", files=up[:3], follow_redirects=False)
    assert r.status_code == 303 and "/files/monthly/job/" in r.headers["location"], r.status_code
    loc = r.headers["location"]
    page = cl.get(loc)
    assert page.status_code == 200
    for _ in range(240):
        if "در حال" not in page.text and "ادامه دارد" not in page.text:
            break
        assert "location.href" in page.text  # self-refreshing progress page
        _t.sleep(0.5)
        page = cl.get(loc)
    assert "۳ فایل از ۳ ثبت شد" in page.text, page.text[:2000]
    assert cl.get("/files/monthly/job/nope").status_code == 404
    wfiles._MONTHLY_WAIT_S = 20.0
    wapp.state._uid = "902"
    assert cl.post("/files/monthly", files=up[:1]).status_code == 403
    wapp.state._uid = "901"
    assert "پیدا نشد" in cl.get(loc).text  # another user's job is not visible
    wapp.state._uid = "903"
    print("OK web multi-file monthly upload (+ background job page)")

    # ---------------- 3) روش پایش انبار
    from services import critical_report_archive as cra
    from services import payesh_critical as pc
    from services.critical_items_report import save_today_counts

    assert len(pc.CATALOG) == 29 and pc.DEFAULT_REQUIREMENT_DAYS == {"domestic": 40, "foreign": 180}
    assert pc.parse_days("۳ ماه") == 90 and pc.parse_days("40") == 40 and pc.parse_days("۶م") == 180
    assert pc.parse_days("0") is None and pc.parse_days("abc") is None
    assert pc.parse_rate_line("۱۵۸۱ ۱٫۵ ۰") == ("1581", {"slab": "1.5", "billet": "0"})
    assert pc.parse_rate_line("1656 بیلت=1500 بلوم=-") == ("1656", {"billet": "1500", "bloom": "-"})
    inv = pd.DataFrame([
        {"category_code": 1581, "id": "378701112222A", "product_name": "شرود", "quantity": 200.4,
         "contractor_or_company": "شرکت", "unit": "No"},
        {"category_code": 1581, "id": "378700001111B", "product_name": "شرود پیمانکار", "quantity": 999,
         "contractor_or_company": "پیمانکار", "unit": "No"},
        {"category_code": 1656, "id": "378712345678C", "product_name": "جرم روکش", "quantity": 100000,
         "contractor_or_company": "شرکت", "unit": "Kg"},
        {"category_code": 1746, "id": "378799999999D", "product_name": "بلنک", "quantity": 5,
         "contractor_or_company": "شرکت", "unit": "No"},
    ])
    stock = pc.stock_by_code(inv)
    assert stock == {"1581": 200.4, "1656": 100000.0, "1746": 5.0}, stock  # contractor row not counted
    assert [r["ID"] for r in pc.contractor_lines(inv)] == ["378700001111B"]
    save_today_counts(db, slab=100, billet=70, bloom=10, user=owner)
    st = pc.load_settings(db)
    c = pc.resolve_counts(db, st)
    assert (c.slab, c.billet, c.bloom) == (100, 70, 10) and "ثبت دستی" in c.source_fa
    f = pc.need_figures("1581", c, st, 200.4)  # 1.3×100/30 = 4.333/day, 180 days → 780 − 201
    assert f["stock"] == 201 and abs(f["daily"] - 130 / 30) < 1e-9 and f["need"] == math.ceil(130 / 30 * 180 - 201)
    assert f["tolerance"] == math.ceil(201 / (130 / 30))
    f = pc.need_figures("1656", c, st, 100000)  # 1515×(70+10)/30 per day × 40 days
    assert f["need"] == math.ceil(1515 * 80 / 30 * 40 - 100000), f
    comp = pc.compute(db, inv)
    codes = [r["کد چهاررقمی"] for r in comp.rows]
    assert "1581" in codes and "1656" in codes and "1647" not in codes  # 1647 has no rate → no need
    assert [r["ردیف"] for r in comp.rows] == list(range(1, len(comp.rows) + 1))
    row1746 = next(r for r in comp.all_items if r["کد چهاررقمی"] == "1746")
    assert row1746["نیاز"] == math.ceil(0.2 * 100 / 30 * 40 - 5)
    # settings
    pc.set_value(db, "span_days", "۱ ماه", owner)
    pc.set_value(db, "req_domestic", "3 ماه", owner)
    pc.set_value(db, "req_foreign", "۲۰۰", owner)
    pc.set_rates(db, "1581", {"slab": "2", "billet": "0"}, owner)
    pc.set_type(db, "1746", "خارجی", owner)
    _st, off = pc.toggle_excluded(db, "1656", owner)
    assert off
    st = pc.load_settings(db)
    assert (st.span_days, st.req_domestic, st.req_foreign) == (30, 90, 200)
    assert st.rate("1581", "slab") == 2 and st.rate("1581", "bloom") == 0 and st.item_type("1746") == "foreign"
    comp = pc.compute(db, inv)
    assert "1656" not in [r["کد چهاررقمی"] for r in comp.rows]
    assert next(r for r in comp.all_items if r["کد چهاررقمی"] == "1656")["وضعیت"] == "غیرفعال"
    f = pc.need_figures("1581", comp.counts, st, 200.4)
    assert f["need"] == math.ceil(2 * 100 / 30 * 200 - 201)
    for bad in (lambda: pc.set_value(db, "span_days", "صفر"), lambda: pc.set_rates(db, "9999", {"slab": 1}),
                lambda: pc.set_type(db, "1581", "چینی"), lambda: pc.set_rates(db, "1581", {"slab": "-3"})):
        try:
            bad()
            raise AssertionError("expected ValueError")
        except ValueError:
            pass
    txt = pc.settings_text_fa(db)
    for must in ("تعداد تاندیش", "تعداد روزِ دورهٔ شمارش", "دورهٔ نیاز اقلام داخلی", "۹۰ روز", "۲۰۰ روز",
                 "اقلام غیرفعال: ۱۶۵۶"):
        assert must in txt, (must, txt)
    pc.reset_settings(db, owner)
    assert pc.load_settings(db).rates == {} and pc.load_settings(db).req_foreign == 180

    # draft through the archive (monkeypatched inventory: the temp DB has no منبع اصلی)
    import analytics.frames as frames

    frames.load_primary_inventory = lambda _db, _u: inv
    report, res = cra.create_draft(db, owner, reno_mode="payesh", source="bot")
    assert res.error is None and report["reno_mode"] == "payesh" and report["reno_label"] == "روش پایش انبار", res.error
    assert report["company_count"] == len(res.comp.rows) and report["contractor_count"] == 1
    files = cra.report_files(db, report)
    assert set(files) == {"xlsx", "company", "contractor"}, files
    wb = load_workbook(files["xlsx"])
    assert len(wb.sheetnames) == 3 and wb.sheetnames[1] == "موجودی پیمانکار" and wb.sheetnames[2] == "تنظیمات و محاسبه"
    ws = wb.worksheets[0]
    vals = [[c.value for c in r] for r in ws.iter_rows()]
    flat = " ".join(str(v) for r in vals for v in r if v is not None)
    assert "لیست اقلام بحرانی نسوز تاندیش" in flat and "این آمار جهت ریخته گری بیلت تعداد ۷۰ تاندیش" in flat, flat[:400]
    assert "روش_پایش" in files["xlsx"].name
    assert cra.normalize_mode("پایش") == "payesh" and cra.normalize_mode("without") == "without"
    report2, _ = cra.approve(db, int(report["id"]), owner)
    assert report2["status"] == "approved"
    print("OK payesh engine + settings + archive")

    # bot: menu, settings screen, callbacks, typed values, report
    client.msgs.clear()
    app.handle_message(dict(msg, text=kb.BTN_CRITICAL_ITEMS))
    assert kb.BTN_CRITICAL_PAYESH_SETTINGS in kb.keyboard_texts(client.msgs[-1][2]) and "روش پایش انبار" in client.msgs[-1][1]
    app.handle_message(dict(msg, text=kb.BTN_CRITICAL_PAYESH_SETTINGS))
    assert "تنظیمات اقلام بحرانی — روش پایش انبار" in client.msgs[-2][1]
    inline = [b["callback_data"] for row in client.msgs[-1][2]["inline_keyboard"] for b in row]
    for a in ("counts", "mode", "span", "reqd", "reqf", "rates", "type", "excl", "reset", "run"):
        assert f"pay|{a}" in inline, (a, inline)

    def cb(data: str, uid: int = 901) -> None:
        app.handle_callback_query({"id": "q", "data": data, "from": {"id": uid, "first_name": "x"},
                                   "message": {"message_id": 7, "chat": {"id": uid}}})

    def say(text: str) -> str:
        app.handle_message(dict(msg, text=text))
        return "\n".join(m[1] for m in client.msgs[-3:])

    cb("pay|span")
    assert "دورهٔ شمارش" in client.msgs[-1][1]
    assert "✅ ذخیره شد" in say("۴۵") and pc.load_settings(db).span_days == 45
    cb("pay|reqd")
    assert "⚠️" in say("هیچ")
    assert "✅" in say("۲ ماه") and pc.load_settings(db).req_domestic == 60
    cb("pay|reqf")
    say("150")
    assert pc.load_settings(db).req_foreign == 150
    cb("pay|rates")
    assert "1581" in client.msgs[-1][1].translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")) or "۱۵۸۱" in client.msgs[-1][1]
    out = say("1581 1.5 0 0\n1678 3")
    assert "نرخ‌ها ذخیره شد" in out, out
    st = pc.load_settings(db)
    assert st.rate("1581", "slab") == 1.5 and st.rate("1678", "slab") == 3
    cb("pay|type")
    say("1678 خارجی")
    assert pc.load_settings(db).item_type("1678") == "foreign"
    cb("pay|excl")
    say("1647 1746")
    assert pc.load_settings(db).excluded == ["1647", "1746"]
    cb("pay|excl")
    say("1746")
    assert pc.load_settings(db).excluded == ["1647"]
    cb("pay|mode")
    cb("pay|cm_log")
    assert pc.load_settings(db).counts_mode == pc.COUNTS_LOG
    cb("pay|cm_latest")
    # cancel inside a prompt
    cb("pay|span")
    app.handle_message(dict(msg, text=kb.BTN_CANCEL))
    assert "901" not in app._critical_pending
    # report from the settings screen and from «📄 تولید گزارش» + payesh button
    n0 = len(client.docs)
    cb("pay|run")
    assert len(client.docs) > n0, client.msgs[-3:]
    assert any("روش پایش انبار" in m[1] and "پیش‌نویس" in m[1] for m in client.msgs[-4:]), client.msgs[-4:]
    app.handle_message(dict(msg, text=kb.BTN_CRITICAL_REPORT))
    rows = client.msgs[-1][2]["inline_keyboard"]
    assert rows[0][0]["callback_data"] == "ci|reno|payesh" and "روش پایش انبار" in client.msgs[-1][1]
    n0 = len(client.docs)
    cb("ci|reno|payesh")
    assert len(client.docs) >= n0 + 2
    cb("pay|reset")
    cb("pay|reset_ok")
    assert pc.load_settings(db).rates == {}
    # technician: denied
    client.msgs.clear()
    cb("pay|span", uid=902)
    assert "902" not in app._critical_pending
    print("OK bot payesh settings flow")

    # web: settings page + save + draft
    wapp.state._uid = "903"
    r = cl.get("/reports/critical-items/payesh-settings")
    assert r.status_code == 200 and "روش پایش انبار" in r.text and "r_1581_slab" in r.text and "req_foreign" in r.text
    form = {"action": "save", "counts_mode": "latest_manual", "span_days": "30", "req_domestic": "۳ ماه",
            "req_foreign": "180", "r_1581_slab": "1.3", "r_1581_billet": "", "r_1581_bloom": "",
            "r_1656_billet": "1600", "t_1746": "foreign", "x_1647": "1"}
    r = cl.post("/reports/critical-items/payesh-settings", data=form, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    st = pc.load_settings(db)
    assert st.req_domestic == 90 and st.rates.get("1656") == {"billet": 1600.0} and "1581" not in st.rates
    assert st.item_type("1746") == "foreign" and st.excluded == ["1647"]
    r = cl.post("/reports/critical-items/payesh-settings", data={**form, "span_days": "x"})
    assert r.status_code == 400 and "نامعتبر" in r.text
    r = cl.post("/reports/critical-items/counts", data={"count_slab": 90, "count_billet": 60, "count_bloom": 5,
                                                        "back": "payesh"}, follow_redirects=False)
    assert r.status_code == 303 and "payesh-settings" in r.headers["location"]
    r = cl.post("/reports/critical-items/draft", data={"renovation": "payesh"}, follow_redirects=False)
    assert r.status_code == 303 and "/reports/critical-items/report/" in r.headers["location"], r.headers
    page = cl.get(r.headers["location"])
    assert page.status_code == 200 and "روش پایش انبار" in page.text and "تنظیمات و محاسبه" in page.text
    rep = cl.get("/reports")
    assert "payesh-settings" in rep.text and 'value="payesh"' in rep.text
    r = cl.post("/reports/critical-items/payesh-settings", data={"action": "reset"}, follow_redirects=False)
    assert r.status_code == 303 and pc.load_settings(db).rates == {}
    wapp.state._uid = "902"
    assert cl.get("/reports/critical-items/payesh-settings").status_code == 403
    print("OK web payesh settings + draft")
    print("smoke_v1723 OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
