#!/usr/bin/env python3
"""v1.7.20 smoke (temp DB only): importing the owner's new «منبع اصلی» file.

Uses the exact file when present (``NASOZ_NEW_SOURCE`` or
/workspace/nasoz-inputs/main_source_2026-11-28.xlsx); otherwise a synthetic file with
the same 22 Persian headers. Checks the full-source upload (owner):
* every data row is kept and every column lands — incl. «ماهیت کالا» and «شماره دستور کار»
* 4-digit codes present only in the file are registered on the owner's replacement
* «ماهیت کالا» maps to the «مصرف» buckets COATING / CASTABLE / BRICK / SPECIAL BRICK
* re-export (cleaned Excel) keeps «ماهیت کالا»
Optional: ``NASOZ_COMPARE_SOURCE`` (xlsx) → prints a row/column/id comparison (read-only).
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
HEADERS = ['کد دسته بندی', 'شناسه مواد', 'شرح کالا', 'ماهیت کالا', 'شماره دستور کار', 'محل استفاده', 'کلید واژه',
           'موجودی', 'اولویت', 'تأمین\u200cکننده', 'سازنده', 'اشتراکی', 'نقطه بحرانی', 'واحد', 'سطح ریخته گری',
           'نوسازی تاندیش بیلت', 'پچینگ تاندیش بیلت', 'نوسازی تاندیش بلوم', 'پچینگ تاندیش بلوم',
           'نوسازی تاندیش اسلب', 'پچینگ تاندیش اسلب', 'گروه نرخ مشترک (ادغام)']


def _synthetic(path: Path) -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "ریز اطلاعات"
    ws.append(HEADERS)
    rows = [
        (1203, "378700009002G", "جرم ریختنی 85 اسلب", "CASTABLE", "1102010000", "اسلب", "بتن 85", 4960, 1,
         "پیمانکار", "داخلی", "خیر", 72080, "Kg", 0, 0, 0, 0, 0, 170, 170, None),
        (1634, "378700005002C", "سد بزرگ", "SPECIAL BRICK", "1102010000/1102030000", "اسلب", "سد", 40, 2,
         "پیمانکار", "داخلی", "بله", 10, "NO", 0, 1, 0, 0, 0, 1, 0, None),
        (1206, "378121741122N", "پوشش تاندیش", "COATING", "1102030000", "بیلت", "پوشش", 70, 1,
         "شرکت", "داخلی", "خیر", 500, "Kg", 0.1, 1.5, 0.5, 2, 1, 3, 1.2, "G1"),
        (1661, "378166110001A", "آجر", "BRICK", "1102020000", "بلوم", "آجر", 5, 3,
         "شرکت", "خارجی", "خیر", 1, "NO", 0, 0, 0, 1, 0, 0, 0, None),
        (1730, "xxxxxxxxxxxxx", "قیف پره دار", "SPECIAL BRICK", "0", "اسلب", "قیف", 0, 0,
         "شرکت", "داخلی", "خیر", 0, "NO", 0, 0, 0, 0, 0, 0, 0, None),
        (1237, "378123174142C", "قلم ماهیت صفر", "0", "1102010000", "اسلب", "صفر", 3, 0,
         "شرکت", "داخلی", "خیر", 0, "Kg", 0, 0, 0, 0, 0, 0, 0, None),
    ]
    for r in rows:
        ws.append(list(r))
    wb.save(path)
    return path


def _file_rows(path: Path) -> tuple[list[str], list[tuple]]:
    from openpyxl import load_workbook

    ws = load_workbook(path, data_only=True)["ریز اطلاعات"]
    rows = list(ws.iter_rows(values_only=True))
    head = [str(h).strip() if h is not None else "" for h in rows[0]]
    data = [r for r in rows[1:] if any(v not in (None, "") for v in r)]
    return head, data


def main() -> int:
    import pandas as pd

    from db.models import Database
    from services import file_upload
    from services import main_source as ms
    from services import permissions as perm
    from config import UPLOAD_DIR

    tmp = Path(_smoke_env.SMOKE_TMP)
    src = Path(os.environ.get("NASOZ_NEW_SOURCE") or DEFAULT_FILE)
    real = src.is_file()
    if not real:
        src = _synthetic(tmp / "synthetic_source.xlsx")
    head, data = _file_rows(src)
    print(f"source: {'REAL ' + src.name if real else 'synthetic'} — {len(data)} rows × {len(head)} cols")

    db = Database(tmp / "new_source.db")
    perm.bind(db)
    db.upsert_user("901", role="owner", display_name="مالک")
    for code in ("1203", "1206", "1634", "1237", "1800"):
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
    assert live is not None and len(live) == len(data), (len(live), len(data), out.text[:800])
    for col in ("item_nature", "work_order", "usage_location", "keyword", "contractor_or_company", "origin",
                "shared", "unit", "critical_point", "rate_group"):
        assert col in live.columns, col
    i_nat = head.index("ماهیت کالا")
    i_wo = head.index("شماره دستور کار")
    file_nat = sorted(str(r[i_nat]).strip() for r in data if r[i_nat] not in (None, ""))
    live_nat = sorted(str(v).strip() for v in live["item_nature"] if str(v).strip() not in ("", "nan", "None"))
    assert file_nat == live_nat, (file_nat[:5], live_nat[:5])
    file_wo = sorted(str(r[i_wo]).strip() for r in data if r[i_wo] not in (None, ""))
    live_wo = sorted(str(v).strip() for v in live["work_order"] if str(v).strip() not in ("", "nan", "None"))
    assert len(file_wo) == len(live_wo), (len(file_wo), len(live_wo))
    # codes only in the file are registered by the owner's replacement
    file_codes = {str(r[0]).strip().zfill(4) for r in data if r[0] not in (None, "")}
    active = {str(c["code"]) for c in db.list_category_codes(active_only=True)}
    assert file_codes <= active, sorted(file_codes - active)
    # «ماهیت کالا» buckets
    buckets = live["item_nature"].map(ms.nature_bucket).value_counts().to_dict()
    assert set(k for k in buckets if k) <= {"COATING", "CASTABLE", "BRICK", "SPECIAL BRICK"}, buckets
    assert ms.nature_bucket("پوشش") == "COATING" and ms.nature_bucket("special brick") == "SPECIAL BRICK"
    assert ms.nature_bucket("0") is None and ms.nature_bucket("") is None
    print("buckets:", {k: v for k, v in buckets.items()})
    # cleaned file keeps the column with its Persian header
    clean = ms.resolve_primary_inventory_path(db, bale_user_id="901")
    hdr = list(pd.read_excel(clean, nrows=0).columns)
    assert any("ماهیت کالا" in str(h) for h in hdr) or "item_nature" in hdr, hdr
    if real:
        assert len(data) == 167 and len(head) == 22, (len(data), len(head))
        dup = live[live["id"].astype(str) == "xxxxxxxxxxxxx"]
        print(f"note: {len(dup)} rows share the placeholder id «xxxxxxxxxxxxx» (codes "
              f"{', '.join(sorted(dup['category_code'].astype(str)))})")

    cmp_path = os.environ.get("NASOZ_COMPARE_SOURCE")
    if cmp_path and Path(cmp_path).is_file():
        old = pd.read_excel(Path(cmp_path))
        old_ids = set(old.iloc[:, 1].astype(str).str.strip()) if len(old.columns) > 1 else set()
        new_ids = set(live["id"].astype(str).str.strip())
        print(f"compare: old {len(old)} rows × {len(old.columns)} cols → new {len(live)} rows × "
              f"{len(head)} cols; ids added {len(new_ids - old_ids)}, removed {len(old_ids - new_ids)}")
    print("smoke_new_source_import OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
