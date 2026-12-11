#!/usr/bin/env python3
"""v1.7.20 smoke (temp DB only): per-section monthly consumption files.

* the real 4-14 sample → section «total»; «مصرف» cached values parsed; Ave column of our
  dashboard equals the plant's Ave column (AVERAGEIF>0 / HEAT-per-TUNDISH from totals)
* synthetic Billet (4-13) / Bloom (4-12, «مصرف» without cached values → Sheet1 fallback) /
  Slab (4-11) files built from the sample → detected by header + «سفارش کار»
* «مجموع بخش‌ها» = Σ quantities, ratios recomputed from the sums; equals the Total file
* re-upload of a section replaces its months (no duplicates); missing section → warning
* header/detail conflicts: mixed «سفارش کار» → Total (backward compatible)
* PRODUCT (TON) of the section files = main-goal tonnage (precedence over «📝 آمار تولید»,
  manual row kept as fallback, raw manual rows untouched)
* monthly summary Excel gets the «مصرف» sheet + HEAT/TUNDISH scatter chart, PDF builds
* bot: «📄 خلاصه مصرف ماهیانه» asks ۱ بیلت ۲ بلوم ۳ اسلب ۴ مجموع بخش‌ها → month range → files
* web: /reports/monthly-summary?section=… (PDF + .xlsx) for the four choices
"""
from __future__ import annotations

import _smoke_env  # noqa: F401,E402

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SAMPLE = ROOT / "samples" / "real" / "monthly_consumption_sample.xlsx"
WO = {"slab": 1102010000, "bloom": 1102020000, "billet": 1102030000}
PAGE = {"slab": "4--11", "bloom": "4--12", "billet": "4--13"}
FACTOR = {"billet": 0.2, "bloom": 0.3}  # slab = rest → Σ sections == Total exactly
QTY_ROWS = {21: "tundish", 22: "heat", 24: "product", 25: "coating", 28: "castable", 31: "brick", 33: "special_brick"}


def _total_qty() -> dict[int, dict[str, float]]:
    from openpyxl import load_workbook

    ws = load_workbook(SAMPLE, data_only=True)["مصرف"]
    return {mo: {k: float(ws.cell(row=r, column=mo + 1).value or 0) for r, k in QTY_ROWS.items()} for mo in range(1, 13)}


def _section_qty(section: str, total: dict) -> dict[int, dict[str, float]]:
    out = {}
    for mo, q in total.items():
        b = {k: round(v * FACTOR["billet"]) for k, v in q.items()}
        bl = {k: round(v * FACTOR["bloom"]) for k, v in q.items()}
        out[mo] = {"billet": b, "bloom": bl, "slab": {k: q[k] - b[k] - bl[k] for k in q}}[section]
    return out


def make_section_file(dst: Path, section: str, *, sheet1_only: bool = False, header: str | None = None,
                      keep_all_detail: bool = False, scale: float = 1.0) -> Path:
    from openpyxl import load_workbook

    from services import monthly_sections as msec

    wb = load_workbook(SAMPLE, data_only=True)
    qty = _section_qty(section, _total_qty())
    if scale != 1.0:
        qty = {mo: {k: round(v * scale) for k, v in q.items()} for mo, q in qty.items()}
    vals = {mo: msec.recompute(dict(q)) for mo, q in qty.items()}
    ws = wb["مصرف"]
    ws["F1"] = header or msec.SECTION_EN[section]
    ws["N3"] = PAGE[section] if header is None else ws["N3"].value
    for i, (_label, key) in enumerate(msec.ROWS):
        r = 21 + i
        for mo in range(1, 13):
            if key is None or key in ("ave_life", "relining", "patching"):
                continue
            ws.cell(row=r, column=mo + 1).value = None if sheet1_only else (vals[mo].get(key) or 0)
    sh = wb["Sheet1"]
    for mo in range(1, 13):
        base = 1 + 17 * (mo - 1)
        for i, key in enumerate(msec.BLOCK_KEYS):
            if key in ("ave_life", "relining", "patching"):
                continue
            sh.cell(row=base + i, column=1, value=vals[mo].get(key) or 0)
        sh.cell(row=218 + mo - 1, column=1, value=vals[mo].get("total_kg_ton") or 0)
    sh.cell(row=217, column=2, value=PAGE[section] if header is None else sh.cell(row=217, column=2).value)
    sh.cell(row=217, column=3, value=header or msec.SECTION_EN[section])
    for c in range(4, 19):  # the Total's own «Ave.» figures do not belong to a section file
        sh.cell(row=217, column=c).value = None
    det = wb["ریز اطلاعات"]
    rows = list(det.iter_rows(min_row=2, values_only=True))
    keep = rows if keep_all_detail else [r for r in rows if r[4] == WO[section]]
    det.delete_rows(2, det.max_row)
    for r in keep:
        det.append(list(r))
    wb.save(dst)
    return dst


def main() -> int:
    from db.models import Database
    from excel.monthly_summary import DASHBOARD_SHEET_NAME, build_monthly_summary, summary_sections_for_pdf
    from pdf.generator import generate_monthly_summary_pdf
    from services import main_goal_persist as mgp
    from services import monthly_sections as msec
    from services import permissions as perm
    from services import production_manual as pm

    tmp = Path(_smoke_env.SMOKE_TMP)

    # 1) real Total sample
    det = msec.detect_section(SAMPLE)
    assert det["section"] == "total" and det["header"]["page"] == "4--14", det
    assert det["detail_groups"] == ["billet", "bloom", "slab"] and det["year"] == 1405 and det["last_month"] == 6
    parsed = msec.parse_dashboard(SAMPLE)
    assert parsed["source"] == "مصرف" and parsed["year"] == 1405 and parsed["report_month"] == 6
    assert [parsed["months"][m]["product"] for m in range(1, 7)] == [25139, 82456, 184207, 124663, 113202, 102358]
    assert parsed["months"][3]["patching"] == 1 and parsed["months"][1]["patching"] is None
    for mo in range(1, 7):  # our formulas == the plant's cached ratios
        rc = msec.recompute({k: parsed["months"][mo][k] for k in msec.QTY_KEYS})
        for k in ("heat_per_tundish", "coating_kg_ton", "castable_kg_ton", "special_kg_ton", "total_kg_ton"):
            assert abs((rc[k] or 0) - (parsed["months"][mo][k] or 0)) < 0.0015, (mo, k, rc[k], parsed["months"][mo][k])

    db_t = Database(tmp / "total.db")
    res = msec.register_upload(db_t, raw_path=SAMPLE)
    assert res["section"] == "total" and res["months"] == [1, 2, 3, 4, 5, 6], res
    dash = msec.dashboard(db_t, msec.ALL, (1405, 1), (1405, 12))
    assert dash and not dash["empty"] and dash["col_labels"] == [1, 2, 3, 4, 5, 6], dash
    plant_ave = {"tundish": 85, "heat": 640, "heat_per_tundish": 7.464, "product": 105337, "coating": 128911,
                 "coating_kg_ton": 1.309, "coating_kg_tundish": 1591, "castable": 31061, "castable_kg_ton": 0.3,
                 "castable_kg_tundish": 354, "brick": 780, "brick_kg_ton": 0.01, "special_brick": 43400,
                 "special_kg_ton": 0.442, "total_kg_ton": 1.933}
    got = {r["key"]: r for r in dash["rows"] if r["key"]}
    for k, v in plant_ave.items():
        tol = 0.0015 if v < 10 else 1.01
        assert abs(float(got[k]["ave"]) - v) <= tol, (k, got[k]["ave"], v)
    assert got["product"]["total"] == 632025 and got["tundish"]["total"] == 515
    assert any("Total" in w for w in dash["warnings"])
    assert msec.dashboard(db_t, "billet", (1405, 1), (1405, 12))["empty"]  # no billet file yet

    # 2) synthetic single-section files
    files = {
        "billet": make_section_file(tmp / "billet_4-13.xlsx", "billet"),
        "bloom": make_section_file(tmp / "bloom_4-12.xlsx", "bloom", sheet1_only=True),
        "slab": make_section_file(tmp / "slab_4-11.xlsx", "slab"),
    }
    for s, p in files.items():
        d = msec.detect_section(p)
        assert d["section"] == s and d["detail_groups"] == [s] and not d["warning"], (s, d)
    assert msec.parse_dashboard(files["bloom"])["source"] == "Sheet1"
    # conflicts
    mixed = make_section_file(tmp / "slab_mixed.xlsx", "slab", keep_all_detail=True)
    d = msec.detect_section(mixed)
    assert d["section"] == "total" and "Total" in d["warning"], d
    tot_hdr = make_section_file(tmp / "billet_total_hdr.xlsx", "billet", header="TOTAL")
    assert msec.detect_section(tot_hdr)["section"] == "total"

    db = Database(tmp / "sections.db")
    perm.bind(db)
    db.upsert_user("901", role="owner", display_name="مالک")
    # only billet + slab first → «مجموع» warns about بلوم
    for s in ("billet", "slab"):
        r = msec.register_upload(db, raw_path=files[s], user={"bale_user_id": "901"})
        assert r["section"] == s and r["months"] == [1, 2, 3, 4, 5, 6], r
        assert "بخش فایل مصرف ماهیانه" in r["note_fa"]
    d2 = msec.dashboard(db, msec.ALL, (1405, 1), (1405, 6))
    assert any("بلوم" in w and "آپلود نشده" in w for w in d2["warnings"]), d2["warnings"]
    plan = msec.resolve_report(db, "bloom", legacy_path=SAMPLE, legacy_label="آخرین فایل")
    assert plan["sources"] == SAMPLE and plan["group"] == "bloom" and any("بلوم" in w for w in plan["warnings"])
    # no tonnage month synthesized while a section is missing
    assert db.get_main_goal_production_by_key("m:1405-01") is None

    r = msec.register_upload(db, raw_path=files["bloom"], user={"bale_user_id": "901"})
    assert r["section"] == "bloom" and r["months"] == [1, 2, 3, 4, 5, 6], r
    total_q = _total_qty()
    d3 = msec.dashboard(db, msec.ALL, (1405, 1), (1405, 6))
    assert not d3["warnings"], d3["warnings"]
    got = {r["key"]: r for r in d3["rows"] if r["key"]}
    for mo in range(1, 7):
        for k in ("tundish", "heat", "product", "coating", "castable", "brick", "special_brick"):
            assert got[k]["values"][mo - 1] == total_q[mo][k], (mo, k)
        rc = msec.recompute(dict(total_q[mo]))
        assert got["coating_kg_ton"]["values"][mo - 1] == rc["coating_kg_ton"]
        assert got["total_kg_ton"]["values"][mo - 1] == rc["total_kg_ton"]
    assert got["product"]["total"] == 632025

    # re-upload replaces (×2 billet)
    make_section_file(tmp / "billet_v2.xlsx", "billet", scale=2.0)
    msec.register_upload(db, raw_path=tmp / "billet_v2.xlsx", user={"bale_user_id": "901"})
    with db.connect() as conn:
        n = conn.execute("SELECT COUNT(*) FROM monthly_section_metrics WHERE section='billet'").fetchone()[0]
    assert n == 6, n
    b1 = msec.metrics(db, "billet")[(1405, 1)]["product"]
    assert b1 == round(round(25139 * 0.2) * 2.0), b1
    msec.register_upload(db, raw_path=files["billet"], user={"bale_user_id": "901"})

    # 3) tonnage: section PRODUCT → main goal (precedence over «📝 آمار تولید», manual = fallback)
    tons = msec.section_tons(db)[(1405, 1)]
    row = db.get_main_goal_production_by_key("m:1405-01")
    assert row and row["tonnage_source"] == "monthly_sections" and row["total_tons"] == 25139, row
    assert db.get_main_goal_production_by_key("m:1405-01", raw=True) is None
    assert "m:1405-01" in db.list_main_goal_period_keys_union()
    assert mgp.usable_production(db, "m:1405-01")["total_tons"] == 25139
    owner = db.get_user("901")
    kg = {k: 0.0 for k, _l, _s in pm.FIELDS}
    for k, _l, sec in pm.FIELDS:
        kg[k] = {"slab": 1_000_000.0, "bloom": 200_000.0, "billet": 300_000.0}[sec] / sum(1 for f in pm.FIELDS if f[2] == sec)
    # month 07: only the manual stats → fallback; month 01: manual stats too → files win
    pm.store(db, pm.ManualProduction(year=1405, month=7, kg=kg, melts=10), user=owner, source="smoke")
    pm.store(db, pm.ManualProduction(year=1405, month=1, kg=kg, melts=10), user=owner, source="smoke")
    m7 = db.get_main_goal_production_by_key("m:1405-07")
    assert m7 and not m7.get("tonnage_source") and abs(float(m7["total_tons"]) - 1500) < 1e-6, m7
    m1 = db.get_main_goal_production_by_key("m:1405-01")
    assert m1["tonnage_source"] == "monthly_sections" and m1["total_tons"] == 25139, m1
    assert abs(float(db.get_main_goal_production_by_key("m:1405-01", raw=True)["total_tons"]) - 1500) < 1e-6
    assert abs(float(pm.get_month(db, 1405, 1)["total_tons"]) - 1500) < 1e-6  # «آمار تولید» edit shows its own
    comp = {o["period_key"]: o for o in mgp.month_completeness(db)}
    assert msec.TONNAGE_NOTE_FA in str(comp["m:1405-01"].get("production_note")), comp["m:1405-01"]
    _ = tons

    # 4) Excel «مصرف» sheet + chart; PDF with the dashboard page
    plan = msec.resolve_report(db, msec.ALL, legacy_path=None, legacy_label=None, start=(1405, 1), end=(1405, 6))
    assert isinstance(plan["sources"], list) and len(plan["sources"]) == 3, plan
    out = tmp / "reports" / "msum_all.xlsx"
    data, xlsx = build_monthly_summary(plan["sources"], excel_out=out, start=(1405, 1), end=(1405, 6),
                                       dashboard=plan["dashboard"])
    from openpyxl import load_workbook

    wb = load_workbook(xlsx)
    assert DASHBOARD_SHEET_NAME in wb.sheetnames, wb.sheetnames
    ws = wb[DASHBOARD_SHEET_NAME]
    assert ws._charts and ws["A20"].value == "MONTH" and ws["A24"].value == "PRODUCT (TON)"
    assert ws["B24"].value == 25139
    ref = build_monthly_summary(SAMPLE, excel_out=tmp / "reports" / "ref.xlsx", start=(1405, 1), end=(1405, 6))[0]
    assert abs(data.grand_kg - ref.grand_kg) < 1e-6, (data.grand_kg, ref.grand_kg)  # 3 files == Total detail
    billet_plan = msec.resolve_report(db, "billet", legacy_path=SAMPLE, legacy_label="x", start=(1405, 1), end=(1405, 6))
    bdata, _bx = build_monthly_summary(billet_plan["sources"], excel_out=tmp / "reports" / "b.xlsx",
                                       group="billet", dashboard=billet_plan["dashboard"])
    assert 0 < bdata.grand_kg < ref.grand_kg
    pdf = generate_monthly_summary_pdf(summary_sections_for_pdf(data), grand_kg=data.grand_kg,
                                       output_path=tmp / "reports" / "msum_all.pdf", dashboard=plan["dashboard"])
    assert pdf.is_file() and pdf.stat().st_size > 3000

    # 5) bot flow
    from bot import handlers as handlers_mod
    from bot import keyboards as kb

    class FakeClient:
        def __init__(self) -> None:
            self.msgs: list[tuple] = []
            self.docs: list[str] = []

        def send_message(self, chat_id, text, reply_markup=None, **_kw):
            self.msgs.append((str(chat_id), text, reply_markup))
            return {"ok": True, "message_id": len(self.msgs)}

        def send_document(self, chat_id, path, *a, **k):
            self.docs.append(str(path))
            return {"ok": True}

        def __getattr__(self, name):
            return lambda *a, **k: {"ok": True}

    client = FakeClient()
    app = handlers_mod.BotApp(client, db)
    if getattr(app, "bg", None) is not None:
        app.bg.executor = None
    app.auto_output_format = "all"
    msg = {"chat": {"id": 901}, "from": {"id": 901, "first_name": "مالک"}, "text": kb.BTN_MONTHLY_SUMMARY}
    app.handle_message(dict(msg))
    assert "۱ بیلت" in client.msgs[-1][1] and kb.BTN_MSUM_ALL in kb.keyboard_texts(client.msgs[-1][2]), client.msgs[-1]
    app.handle_message(dict(msg, text=kb.BTN_MSUM_BILLET))
    assert "بازه ماه" in client.msgs[-1][1], client.msgs[-1][1]
    assert app._msum_choice.get("901") == "billet"
    app._clear_analysis_pending("901")
    n_docs = len(client.docs)
    app._run_monthly_summary(dict(msg), owner, (1405, 1), (1405, 6), "1405/01 تا 1405/06")
    assert len(client.docs) >= n_docs + 2, (client.docs, client.msgs[-3:])
    xl = [p for p in client.docs[n_docs:] if p.endswith(".xlsx")][0]
    assert DASHBOARD_SHEET_NAME in load_workbook(xl).sheetnames
    assert "بیلت" in "\n".join(m[1] for m in client.msgs[-4:])
    # upload through the bot («مصرف ماهیانه مواد») registers the section
    up_files = {"u1": files["slab"]}
    client.download_file = lambda fid, dest: Path(shutil.copy2(up_files[fid], dest))
    app.on_pick_file_type(dict(msg), "monthly_consumption", return_menu="upload")
    app.on_document(dict(msg, document={"file_id": "u1", "file_name": "slab_4-11.xlsx"}))
    up_text = "\n".join(m[1] for m in client.msgs[-6:])
    # v1.7.23: per-file line now, coverage table in the batch summary («✅ پایان آپلود …»)
    assert "✅ slab_4-11.xlsx" in up_text and "بخش: اسلب" in up_text and "سال: ۱۴۰۵" in up_text, up_text
    app.handle_message(dict(msg, text=kb.BTN_MONTHLY_BATCH_DONE))
    up_text = client.msgs[-1][1]
    assert "نتیجهٔ آپلود چندفایلی" in up_text, up_text
    assert "اسلب ✅" in up_text and "بیلت ✅" in up_text, up_text
    # typed choice «4» → مجموع
    app.handle_message(dict(msg))
    app.handle_message(dict(msg, text="4"))
    assert app._msum_choice.get("901") == msec.ALL

    # 6) web parity
    from fastapi.testclient import TestClient

    import web.app as web_app_mod
    from web.services import reports as report_svc

    for choice in ("billet", "bloom", "slab", "all"):
        pdf_p, xl_p, err = report_svc.generate_monthly_summary_files(db, owner, choice)
        assert not err and pdf_p.is_file() and xl_p.is_file(), (choice, err)
        assert DASHBOARD_SHEET_NAME in load_workbook(xl_p).sheetnames, choice
    html = (ROOT / "web" / "templates" / "reports.html").read_text(encoding="utf-8")
    for choice in ("billet", "bloom", "slab", "all"):
        assert f"/reports/monthly-summary?section={choice}" in html and f"/reports/monthly-summary.xlsx?section={choice}" in html
    for lab in ("۱ بیلت", "۲ بلوم", "۳ اسلب", "۴ مجموع بخش‌ها"):
        assert lab in html and lab in (kb.BTN_MSUM_BILLET, kb.BTN_MSUM_BLOOM, kb.BTN_MSUM_SLAB, kb.BTN_MSUM_ALL)
    _ = TestClient, web_app_mod, shutil
    print("smoke_monthly_sections OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
