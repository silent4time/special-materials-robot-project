#!/usr/bin/env python3
"""v1.7.25 — آپلود موجودی انبار: قلمِ غایب از فایل، فقط موجودی‌اش صفر می‌شود.

روی رفتار ۱.۷.۲۴ این آزمون شکست می‌خورد: شناسه‌ای که در فایل جدید نیست
موجودی قبلی‌اش را نگه می‌داشت. ردیف حذف نمی‌شود و بقیهٔ ستون‌ها همان می‌مانند.

موارد خاص:
* شناسهٔ موقت «xxxxxxxxxxxxx» و شناسهٔ غیریکتا کلید نیستند و صفر نمی‌شوند.
* کد ۱۸۰۰ موجود اگر در فایل نباشد فقط موجودی‌اش صفر می‌شود؛ ردیف تازهٔ ۱۸۰۰ اضافه نمی‌شود.
* فایل خالی، فایل بدون موجودی عددی، فایل نامعتبر، و فایلی که بعد از رد شدن ردیفی ندارد، چیزی را صفر نمی‌کنند.
* موجودی پیمانکار همان ستون «موجودی» است. موجودی روزانهٔ سایت جداست و دست نمی‌خورد.
"""
from __future__ import annotations

import _smoke_env  # noqa: F401,E402

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

COMPANY = "378121641252L"
CONTRACTOR = "378700009002G"
KEEP = "378121741122N"
SURPLUS = "378180000001Y"
NEW_1800 = "378180000099Z"
DUP = "378120399999Z"
PH = "xxxxxxxxxxxxx"


def _stock_xlsx(path: Path, rows) -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "ریز اطلاعات"
    ws.append(["کد دسته بندي", "کد و شرح کالا", "موجودي"])
    for code, iid, name, qty in rows:
        ws.append([code, f"{iid} - {name}   ", qty])
    wb.save(path)
    return path


def _qty_by_name(df, item_id: str) -> dict[str, float]:
    sub = df[df["id"].astype(str).str.strip() == item_id]
    out = {}
    for _, row in sub.iterrows():
        out[str(row["product_name"]).strip()] = float(row["quantity"])
    return out


def main() -> int:
    import pandas as pd

    from config import UPLOAD_DIR
    from db.models import Database
    from services import file_upload, main_source as ms, permissions as perm

    # --- pure merge: this assertion is false on 1.7.24 (absent qty stayed 40) ---
    old = pd.DataFrame([
        {"id": COMPANY, "category_code": "1203", "product_name": "بتن شرکت", "quantity": 100,
         "unit": "Kg", "priority": 3, "contractor_or_company": "شرکت", "slab_renovation": 3},
        {"id": CONTRACTOR, "category_code": "1203", "product_name": "بتن پیمانکار", "quantity": 40,
         "unit": "No", "priority": 1, "contractor_or_company": "پیمانکار", "slab_renovation": 5},
        {"id": SURPLUS, "category_code": "1800", "product_name": "مازاد", "quantity": 8,
         "unit": "Kg", "priority": 0, "contractor_or_company": "شرکت", "keyword": "مازاد"},
        {"id": PH, "category_code": "1730", "product_name": "قیف ۲۵", "quantity": 3, "unit": "No"},
        {"id": PH, "category_code": "1731", "product_name": "قیف ۳۰", "quantity": 4, "unit": "No"},
        {"id": PH, "category_code": "1732", "product_name": "قیف ۳۵", "quantity": 5, "unit": "No"},
        {"id": DUP, "category_code": "1203", "product_name": "تکرار الف", "quantity": 11, "unit": "Kg"},
        {"id": DUP, "category_code": "1203", "product_name": "تکرار ب", "quantity": 12, "unit": "Kg"},
    ])
    new = pd.DataFrame([
        {"id": COMPANY, "category_code": "1203", "product_name": "نام دیگر در فایل", "quantity": 15, "unit": "عدد"},
        {"id": PH, "category_code": "1730", "product_name": "نباید اثر کند", "quantity": 99, "unit": "Kg"},
    ])
    merged, info = ms.merge_stock_update(ms.ensure_inventory_columns(old), ms.ensure_inventory_columns(new))
    by_id = merged.groupby(merged["id"].astype(str).str.strip())
    company = by_id.get_group(COMPANY).iloc[0]
    contractor = by_id.get_group(CONTRACTOR).iloc[0]
    surplus = by_id.get_group(SURPLUS).iloc[0]
    assert float(company["quantity"]) == 15
    assert company["product_name"] == "بتن شرکت" and company["unit"] == "Kg"
    assert float(company["slab_renovation"]) == 3 and int(company["priority"]) == 3
    assert float(contractor["quantity"]) == 0, contractor["quantity"]  # old behavior kept 40
    assert contractor["product_name"] == "بتن پیمانکار"
    assert contractor["contractor_or_company"] == "پیمانکار"
    assert contractor["unit"] == "No" and float(contractor["slab_renovation"]) == 5
    assert float(surplus["quantity"]) == 0 and surplus["product_name"] == "مازاد"
    assert surplus["keyword"] == "مازاد" and str(surplus["category_code"]).zfill(4) == "1800"
    assert _qty_by_name(merged, PH) == {"قیف ۲۵": 3.0, "قیف ۳۰": 4.0, "قیف ۳۵": 5.0}
    assert _qty_by_name(merged, DUP) == {"تکرار الف": 11.0, "تکرار ب": 12.0}
    assert len(merged) == len(old)
    assert info["zeroed"] == 2 and info["updated"] == 1 and not info["added"]
    assert "صفر شد" in ms.stock_update_note_fa(info)
    assert {m["آیدی"] for m in info["missing"]} == {CONTRACTOR, SURPLUS}

    # explicit zero in the file is a real snapshot: the other unique id is zeroed too
    zero_file = pd.DataFrame([
        {"id": COMPANY, "category_code": "1203", "product_name": "بتن شرکت", "quantity": 0, "unit": "Kg"},
    ])
    zmerged, zinfo = ms.merge_stock_update(old, zero_file)
    zco = zmerged[zmerged["id"].astype(str) == COMPANY].iloc[0]
    zcon = zmerged[zmerged["id"].astype(str) == CONTRACTOR].iloc[0]
    assert float(zco["quantity"]) == 0 and float(zcon["quantity"]) == 0 and zinfo["zeroed"] >= 1
    assert _qty_by_name(zmerged, PH) == {"قیف ۲۵": 3.0, "قیف ۳۰": 4.0, "قیف ۳۵": 5.0}

    # empty / unusable snapshots must not zero anything
    for label, frame in (
        ("empty", pd.DataFrame()),
        ("none", None),
        ("placeholder-only", pd.DataFrame([
            {"id": PH, "category_code": "1730", "product_name": "x", "quantity": 99, "unit": "No"},
        ])),
        ("blank-qty", pd.DataFrame([
            {"id": COMPANY, "category_code": "1203", "product_name": "بتن شرکت", "quantity": None, "unit": "Kg"},
        ])),
    ):
        kept, kinfo = ms.merge_stock_update(old, frame)
        got = kept[kept["id"].astype(str) == CONTRACTOR].iloc[0]
        assert float(got["quantity"]) == 40, (label, got["quantity"])
        assert kinfo.get("zeroed", 0) == 0, label
        assert kinfo.get("zero_skipped") in {"empty", "no_applicable_rows"}, (label, kinfo)

    # --- shared upload pipeline (bot and web both call this) ---
    tmp = Path(_smoke_env.SMOKE_TMP)
    db = Database(tmp / "v1725.db")
    perm.bind(db)
    db.upsert_user("901", role="owner", display_name="مالک")
    for code in ("1203", "1206", "1730", "1731", "1732", "1800"):
        db.add_category_code(code, created_by="901")
    base = dict(work_order="1102010000", keyword="بتن", origin="داخلی", shared="خیر", critical_point=10,
                unit="Kg", casting_floor=0, billet_renovation=1, billet_patching=0, bloom_renovation=0,
                bloom_patching=0, slab_renovation=3, slab_patching=1, rate_group="", usage_location="اسلب",
                item_nature="CASTABLE")
    source = pd.DataFrame([
        dict(category_code="1203", id=COMPANY, product_name="بتن شرکت", quantity=100, priority=3,
             contractor_or_company="شرکت", **base),
        dict(category_code="1203", id=CONTRACTOR, product_name="بتن پیمانکار", quantity=40, priority=1,
             contractor_or_company="پیمانکار", unit="No", slab_renovation=5, **{k: v for k, v in base.items() if k not in {"unit", "slab_renovation"}}),
        dict(category_code="1206", id=KEEP, product_name="قلم باقی", quantity=70, priority=2,
             contractor_or_company="شرکت", **base),
        dict(category_code="1800", id=SURPLUS, product_name="مازاد", quantity=8, priority=0,
             contractor_or_company="شرکت", keyword="مازاد", **{k: v for k, v in base.items() if k != "keyword"}),
        dict(category_code="1730", id=PH, product_name="قیف ۲۵", quantity=3, priority=1,
             contractor_or_company="شرکت", unit="No", **{k: v for k, v in base.items() if k != "unit"}),
        dict(category_code="1731", id=PH, product_name="قیف ۳۰", quantity=4, priority=1,
             contractor_or_company="شرکت", unit="No", **{k: v for k, v in base.items() if k != "unit"}),
        dict(category_code="1732", id=PH, product_name="قیف ۳۵", quantity=5, priority=1,
             contractor_or_company="شرکت", unit="No", **{k: v for k, v in base.items() if k != "unit"}),
        dict(category_code="1203", id=DUP, product_name="تکرار الف", quantity=11, priority=1,
             contractor_or_company="شرکت", **base),
        dict(category_code="1203", id=DUP, product_name="تکرار ب", quantity=12, priority=1,
             contractor_or_company="شرکت", **base),
    ])
    ms.persist_primary_frame(db, source, bale_user_id="901")
    day = db.tehran_today()
    db.upsert_site_stock_entry(
        bale_user_id="901", tundish_group="slab", item_id=COMPANY, quantity=12.5,
        item_name_snapshot="بتن شرکت", actor_display_name="مالک",
    )
    owner = db.get_user("901")
    session = db.get_or_create_session("901")
    dest_dir = UPLOAD_DIR / "901" / str(session["id"])
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "product_inventory.xlsx"

    def upload(path: Path):
        shutil.copy2(path, dest)
        session_now = db.get_or_create_session("901")
        return file_upload.process_upload(
            db, owner, dest, "product_inventory", session=session_now,
            upload_origin="upload", actor_fa="مالک",
        )

    def live_qty(item_id: str) -> float:
        frame = ms.load_primary_frame(db, bale_user_id="901")
        row = frame[frame["id"].astype(str).str.strip() == item_id].iloc[0]
        return float(row["quantity"])

    bad = _stock_xlsx(tmp / "bad.xlsx", [(1203, COMPANY, "بتن شرکت", "ندارد")])
    out_bad = upload(bad)
    assert not out_bad.ok, out_bad.text
    assert live_qty(COMPANY) == 100 and live_qty(CONTRACTOR) == 40 and live_qty(SURPLUS) == 8

    # «xxxxxxxxxxxxx» has no digit, so the warehouse parser drops it. A file of only
    # that row keeps no usable line and must not zero the source.
    out_ph = upload(_stock_xlsx(tmp / "ph.xlsx", [(1730, PH, "قیف پره دار", 99)]))
    assert not out_ph.ok, out_ph.text
    live = ms.load_primary_frame(db, bale_user_id="901")
    assert _qty_by_name(live, PH) == {"قیف ۲۵": 3.0, "قیف ۳۰": 4.0, "قیف ۳۵": 5.0}
    assert live_qty(COMPANY) == 100 and live_qty(CONTRACTOR) == 40 and live_qty(KEEP) == 70

    # a file of only a new کد 1800 is rejected from the snapshot, so nothing is zeroed
    out_1800 = upload(_stock_xlsx(tmp / "only1800.xlsx", [(1800, NEW_1800, "مازاد تازه", 2)]))
    assert out_1800.ok, out_1800.text
    live = ms.load_primary_frame(db, bale_user_id="901")
    assert NEW_1800 not in set(live["id"].astype(str))
    assert live_qty(SURPLUS) == 8 and live_qty(COMPANY) == 100 and live_qty(CONTRACTOR) == 40

    out_ok = upload(_stock_xlsx(tmp / "partial.xlsx", [
        (1203, COMPANY, "نام دیگر در فایل", 15),
        (1206, KEEP, "قلم باقی", 70),
        (1730, PH, "قیف پره دار", 99),
    ]))
    assert out_ok.ok, out_ok.text
    assert "صفر شد" in out_ok.text, out_ok.text
    live = ms.load_primary_frame(db, bale_user_id="901")
    company = live[live["id"].astype(str) == COMPANY].iloc[0]
    contractor = live[live["id"].astype(str) == CONTRACTOR].iloc[0]
    surplus = live[live["id"].astype(str) == SURPLUS].iloc[0]
    keep = live[live["id"].astype(str) == KEEP].iloc[0]
    assert float(company["quantity"]) == 15 and company["product_name"] == "بتن شرکت"
    assert company["unit"] == "Kg" and float(company["slab_renovation"]) == 3
    assert float(contractor["quantity"]) == 0 and contractor["product_name"] == "بتن پیمانکار"
    assert contractor["contractor_or_company"] == "پیمانکار" and contractor["unit"] == "No"
    assert float(contractor["slab_renovation"]) == 5
    assert float(surplus["quantity"]) == 0 and surplus["product_name"] == "مازاد"
    assert str(surplus["category_code"]).zfill(4) == "1800"
    assert float(keep["quantity"]) == 70 and keep["product_name"] == "قلم باقی"
    assert _qty_by_name(live, PH) == {"قیف ۲۵": 3.0, "قیف ۳۰": 4.0, "قیف ۳۵": 5.0}
    assert _qty_by_name(live, DUP) == {"تکرار الف": 11.0, "تکرار ب": 12.0}
    assert len(live) == len(source)
    site = db.list_site_stock_entries(entry_date=day, tundish_group="slab", item_id=COMPANY)
    assert site and float(site[0]["quantity"]) == 12.5, site

    # web panel uses the same pipeline
    from fastapi.testclient import TestClient

    from web.app import create_app
    from web.auth_web import set_credential
    from web.deps import get_db

    wapp = create_app()
    wapp.dependency_overrides[get_db] = lambda: db
    set_credential(db, bale_user_id="901", username="own901", password="secret901")
    wc = TestClient(wapp)
    login = wc.post("/login", data={"username": "own901", "password": "secret901"}, follow_redirects=False)
    assert login.status_code in (302, 303), login.status_code
    web_file = _stock_xlsx(tmp / "web.xlsx", [
        (1203, COMPANY, "نام دیگر در فایل", 15),
        (1203, CONTRACTOR, "بتن پیمانکار", 4),
    ])
    r = wc.post("/files/stock", files={"file": ("web.xlsx", web_file.read_bytes(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert r.status_code == 200 and "موجودی روزانه به‌روزرسانی شد" in r.text, r.text[-800:]
    assert "صفر شد" in r.text
    live = ms.load_primary_frame(db, bale_user_id="901")
    assert float(live[live["id"].astype(str) == COMPANY].iloc[0]["quantity"]) == 15
    assert live[live["id"].astype(str) == COMPANY].iloc[0]["product_name"] == "بتن شرکت"
    assert float(live[live["id"].astype(str) == CONTRACTOR].iloc[0]["quantity"]) == 4
    assert live[live["id"].astype(str) == CONTRACTOR].iloc[0]["contractor_or_company"] == "پیمانکار"
    assert float(live[live["id"].astype(str) == KEEP].iloc[0]["quantity"]) == 0
    assert live[live["id"].astype(str) == KEEP].iloc[0]["product_name"] == "قلم باقی"
    assert float(live[live["id"].astype(str) == SURPLUS].iloc[0]["quantity"]) == 0
    assert _qty_by_name(live, PH) == {"قیف ۲۵": 3.0, "قیف ۳۰": 4.0, "قیف ۳۵": 5.0}
    assert _qty_by_name(live, DUP) == {"تکرار الف": 11.0, "تکرار ب": 12.0}
    site = db.list_site_stock_entries(entry_date=day, tundish_group="slab", item_id=COMPANY)
    assert site and float(site[0]["quantity"]) == 12.5, site

    print("smoke_v1725 OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
