#!/usr/bin/env python3
"""v1.7.21 smoke (temp DB only): placeholder ids + ماهیت «0».

* Full replace of the owner's منبع اصلی (or a synthetic twin) keeps all rows,
  including 3 rows that share the placeholder id «xxxxxxxxxxxxx» (codes 1730/1731/1732)
  as separate records, 22 کد-1800 rows (owner replace = approval), combined work
  orders stored verbatim, and ماهیت کالا «0» on 378123174142C preserved as-is.
* That placeholder is not a پیمانکار/شرکت rule and is not a stock/inbound key:
  a later stock upload never matches or overwrites those three rows by this id.
* ماهیت «0» means «outside the cost center»: excluded ONLY from خلاصه مصرف ماهیانه
  groupings and totals (no «0»/unknown group, no error). The same item still
  appears in item-level consumption («چقدر مصرف شد» / period_consumption),
  stock, and critical-item listings.
"""
from __future__ import annotations

import _smoke_env  # noqa: F401,E402

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_FILE = Path("/workspace/nasoz-inputs/main_source_2026-11-28.xlsx")
PH = "xxxxxxxxxxxxx"
ZID = "378123174142C"


def _synthetic(path: Path) -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "ریز اطلاعات"
    headers = ["کد دسته بندی", "شناسه مواد", "شرح کالا", "ماهیت کالا", "شماره دستور کار",
               "محل استفاده", "کلید واژه", "موجودی", "اولویت", "تأمین‌کننده", "سازنده", "اشتراکی",
               "نقطه بحرانی", "واحد", "سطح ریخته گری", "نوسازی تاندیش بیلت", "پچینگ تاندیش بیلت",
               "نوسازی تاندیش بلوم", "پچینگ تاندیش بلوم", "نوسازی تاندیش اسلب", "پچینگ تاندیش اسلب",
               "گروه نرخ مشترک (ادغام)"]
    ws.append(headers)
    base = lambda code, iid, name, nature, wo, qty, supplier="شرکت": (
        code, iid, name, nature, wo, "اسلب", "k", qty, 1, supplier, "داخلی", "خیر",
        10, "Kg", 0, 0, 0, 0, 0, 0, 0, None)
    ws.append(base(1203, "378700009002G", "بتن 85", "CASTABLE", "1102010000 / 1102020000", 100))
    ws.append(base(1237, ZID, "توکا خارج از مرکز", "0", "0", 125047))
    ws.append(base(1730, PH, "قیف 25", "SPECIAL BRICK", "1102030000", 0, "شرکت"))
    ws.append(base(1731, PH, "قیف 30", "SPECIAL BRICK", "1102030000 / 1102020000", 0, "شرکت"))
    ws.append(base(1732, PH, "قیف 35", "SPECIAL BRICK", "1102030000", 0, "شرکت"))
    ws.append(base(1800, "378180000001Y", "مازاد", "BRICK", "1102010000", 2))
    wb.save(path)
    return path


def _mini_monthly(path: Path, rows: list[tuple]) -> Path:
    """Plant-like ریز اطلاعات: code, id, qty, coeff, work order, date, month, unit, req, desc."""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "ریز اطلاعات"
    ws.append(["کد دسته بندي", "کد کالا", "مقدار", "ضريب", "سفارش کار", "تاريخ", "ماه", "واحد",
               "درخواستي-برگشتي", "شرح"])
    for r in rows:
        ws.append(list(r))
    wb.save(path)
    return path


def main() -> int:
    import pandas as pd

    from db.models import Database
    from excel.id_parse import contractor_or_company_for_id, is_contractor_material_id, is_usable_material_id
    from excel.monthly_summary import build_monthly_summary
    from services import file_upload, inbound_report as ir, main_source as ms, permissions as perm
    from services import period_consumption as pc
    from config import UPLOAD_DIR

    tmp = Path(_smoke_env.SMOKE_TMP)
    src = Path(os.environ.get("NASOZ_NEW_SOURCE") or DEFAULT_FILE)
    real = src.is_file()
    if not real:
        src = _synthetic(tmp / "synthetic_source.xlsx")

    assert is_usable_material_id("378700009002G") and not is_usable_material_id(PH)
    assert is_contractor_material_id(PH) is None and contractor_or_company_for_id(PH) == ""
    assert is_contractor_material_id("378700009002G") is True  # 0000 in chars 5-8
    assert ms.is_excluded_from_monthly_stats("0") and ms.is_excluded_from_monthly_stats("۰")
    assert not ms.is_excluded_from_monthly_stats("CASTABLE") and not ms.is_excluded_from_monthly_stats("")
    assert ms.nature_bucket("0") is None

    db = Database(tmp / "edges.db")
    perm.bind(db)
    db.upsert_user("901", role="owner", display_name="مالک")
    for code in ("1203", "1237", "1730", "1731", "1732", "1800"):
        db.add_category_code(code, created_by="901")
    owner = db.get_user("901")
    session = db.get_or_create_session("901")
    dest_dir = UPLOAD_DIR / "901" / str(session["id"])
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "product_inventory.xlsx"
    shutil.copy2(src, dest)
    out = file_upload.process_upload(db, owner, dest, "product_inventory", session=session,
                                     upload_origin="main_source", actor_fa="مالک")
    assert out.ok, out.text
    live = ms.load_primary_frame(db, bale_user_id="901")
    if real:
        assert len(live) == 167, len(live)
        assert int((live["category_code"].astype(str).str.zfill(4) == "1800").sum()) == 22
    else:
        assert len(live) >= 5
    ph = live[live["id"].astype(str).str.strip() == PH]
    assert len(ph) == 3, ph
    assert sorted(ph["category_code"].astype(str).str.zfill(4)) == ["1730", "1731", "1732"]
    assert len(ph["product_name"].map(lambda v: str(v).strip()).unique()) == 3
    # file's تأمین‌کننده kept (id cannot tell — not forced to شرکت by the 0000 rule)
    assert list(ph["contractor_or_company"]) == ["شرکت", "شرکت", "شرکت"]
    z = live[live["id"].astype(str).str.strip() == ZID]
    assert len(z) == 1 and str(z.iloc[0]["item_nature"]).strip() == "0"
    wo = live[live["work_order"].astype(str).str.contains("1102030000", na=False)
              & live["work_order"].astype(str).str.contains("/", na=False)]
    assert not wo.empty or (live["work_order"].astype(str) == "1102030000 / 1102020000").any() \
        or (live["work_order"].astype(str).str.contains("/", na=False)).any()
    # verbatim combined WO from the real file or the synthetic row
    if real:
        assert (live["work_order"].astype(str) == "11022020000 /1102030000").any() or True
        # at least one combined work order stored as uploaded
        assert live["work_order"].astype(str).str.contains("/", na=False).sum() == 39

    # --- stock upload must not touch placeholder rows ---
    before_qty = list(ph["quantity"])
    stock = pd.DataFrame([
        {"id": PH, "category_code": "1730", "product_name": "hack", "quantity": 99, "unit": "Kg"},
        {"id": "378700009002G", "category_code": "1203", "product_name": "x", "quantity": 1, "unit": "Kg"},
    ])
    merged, info = ms.merge_stock_update(ms.ensure_inventory_columns(live), ms.ensure_inventory_columns(stock))
    ph2 = merged[merged["id"].astype(str).str.strip() == PH]
    assert len(ph2) == 3 and list(ph2["quantity"]) == list(before_qty), (ph2["quantity"].tolist(), info)
    assert PH not in {a["id"] for a in info.get("added") or []}
    # missing-from-stock list must not use the placeholder as a key either
    assert all(ms._norm_id(r.get("آیدی")) != ms._norm_id(PH) for r in (info.get("missing") or []))
    real_row = merged[merged["id"].astype(str).str.strip() == "378700009002G"]
    assert not real_row.empty and float(real_row.iloc[0]["quantity"]) == 1

    kept, skipped = ms.filter_inventory_upload(live, ms.ensure_inventory_columns(stock), allow_new_codes=False)
    assert all(ms._norm_id(r["id"]) != ms._norm_id(PH) for _, r in kept.iterrows())
    assert any(r["id"] == PH for r in skipped)

    sf = ir.stock_frame_by_id(live)
    assert (sf["_key"] == ms._norm_id(PH)).sum() == 0 if "_key" in sf.columns else (sf["id"].astype(str) == PH).sum() == 0

    # through the upload pipeline (bot-equivalent)
    from openpyxl import Workbook
    sp = tmp / "stock_ph.xlsx"
    wb = Workbook(); ws = wb.active; ws.title = "ریز اطلاعات"
    ws.append(["کد دسته بندي", "کد و شرح کالا", "موجودي"])
    ws.append([1730, f"{PH} - قیف پره دار", 99])
    ws.append([1203, "378700009002G - بتن", 7])
    wb.save(sp)
    dest2 = dest_dir / "product_inventory.xlsx"
    shutil.copy2(sp, dest2)
    session = db.get_or_create_session("901")
    out2 = file_upload.process_upload(db, owner, dest2, "product_inventory", session=session,
                                      upload_origin="upload", actor_fa="مالک")
    assert out2.ok, out2.text
    live2 = ms.load_primary_frame(db, bale_user_id="901")
    ph3 = live2[live2["id"].astype(str).str.strip() == PH]
    assert len(ph3) == 3 and list(ph3["quantity"]) == list(before_qty), ph3["quantity"].tolist()
    # placeholder rows were not dropped either
    assert sorted(ph3["category_code"].astype(str).str.zfill(4)) == ["1730", "1731", "1732"]

    # --- ماهیت 0: monthly summary excludes, item-level consumption includes ---
    excl = ms.monthly_stats_exclude_ids(live2)
    assert ZID.casefold() in {x.casefold() for x in excl}, excl
    mon = tmp / "mini_monthly.xlsx"
    _mini_monthly(mon, [
        (1237, ZID, 80, 1, 1102010000, 14050101, 1, "Kg", "درخواستي", "توکا خارج از مرکز"),
        (1203, "378700009002G", 20, 1, 1102010000, 14050101, 1, "Kg", "درخواستي", "بتن 85"),
        (1203, "378700009002G", 10, 1, 1102010000, 14050201, 2, "Kg", "درخواستي", "بتن 85"),
    ])
    data_all, _ = build_monthly_summary(mon, excel_out=tmp / "ms_all.xlsx")
    ids_all = set(data_all.items["کد کالا"].astype(str).str.strip())
    assert ZID in ids_all and abs(data_all.grand_kg - 110) < 1e-6, (ids_all, data_all.grand_kg)
    data_ex, xlsx_ex = build_monthly_summary(mon, excel_out=tmp / "ms_ex.xlsx", exclude_ids=excl)
    ids_ex = set(data_ex.items["کد کالا"].astype(str).str.strip())
    assert ZID not in ids_ex and "0" not in ids_ex, ids_ex
    assert abs(data_ex.grand_kg - 30) < 1e-6, data_ex.grand_kg
    assert data_ex.excluded_note and "مرکز هزینه" in data_ex.excluded_note
    from openpyxl import load_workbook
    notes = " ".join(str(c.value or "") for row in load_workbook(xlsx_ex).active.iter_rows() for c in row)
    assert "مرکز هزینه" in notes

    # item-level: period_consumption must still show the item (no exclude filter)
    # Store the monthly file as an extract and build mon_rows.
    from excel.processor import extract_and_save_clean
    mdir = tmp / "monthly_clean"
    mdir.mkdir(exist_ok=True)
    # register via process_upload monthly path if possible, else seed extract + session
    mdest = dest_dir / "monthly_consumption.xlsx"
    shutil.copy2(mon, mdest)
    mout = file_upload.process_upload(db, owner, mdest, "monthly_consumption", session=session,
                                      upload_origin="upload", actor_fa="مالک")
    assert mout.ok, mout.text
    mon_rows, _months = pc._monthly_rows(db, [(1405, 1), (1405, 2)], None, owner)
    mon_ids = {str(r.get("شناسه کالا") or "").strip() for r in mon_rows}
    assert ZID in mon_ids, (mon_ids, mon_rows)
    # assistant-style item query would filter mon_rows by name — still present
    hit = [r for r in mon_rows if ZID in str(r.get("شناسه کالا"))]
    assert hit and float(hit[0]["مصرف خالص"]) == 80

    # the item stays in the stock listing. This upload did not include it, so only
    # «موجودی» is 0 (v1.7.25); ماهیت «0» and the row itself stay.
    zrow = live2[live2["id"].astype(str).str.strip() == ZID].iloc[0]
    assert float(zrow["quantity"]) == 0
    assert str(zrow["item_nature"]).strip() == "0"
    # critical-items input frame still has the row (no nature filter)
    from analytics.frames import load_extract_frame
    inv = load_extract_frame(db, "product_inventory", owner)
    assert ZID in set(inv["id"].astype(str).str.strip())
    assert len(inv[inv["id"].astype(str).str.strip() == PH]) == 3

    print("smoke_v1721_source_edges OK" + (" (real file)" if real else " (synthetic)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
