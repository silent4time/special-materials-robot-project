#!/usr/bin/env python3
"""v1.7.20 smoke (temp DB only): «منبع اصلی» guard rules from the owner's 1405/09 request.

* a stock upload changes ONLY «موجودی»: names / codes / units in the file never overwrite
  the source; blank cells the file could fill become an owner/manager request
* never a کد 1800 row without owner/manager approval: stock upload → request (bot ✅/❌),
  record edit to 1800 by a non-approver → request; approval applies it
* a new id whose 4-digit code exists (not 1800) is added automatically with the
  same-code values («ماهیت کالا»، اشتراکی، واحد …) + id rule (ارقام ۵ تا ۸ = 0000 → پیمانکار);
  uploader + owner/manager are told; «🆕 تکمیل رکوردهای جدید» list (bot + web) until edited
* full replacement by a non-approver waits for approval (live unchanged, DB backup on ✅)
* monthly file «محل استفاده» proposals → request (older pending one superseded)
* «ماهیت کالا» column: import / display / export
"""
from __future__ import annotations

import _smoke_env  # noqa: F401,E402

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

A, B, C = "378121641252L", "378121641302R", "378121741122N"
NEW_OK, NEW_UNK, NEW_1800 = "378100009999Q", "378199990001X", "378180000001Y"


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


def main() -> int:
    import pandas as pd

    from bot import handlers as handlers_mod
    from bot import keyboards as kb
    from db.models import Database
    from services import main_source as ms
    from services import main_source_approvals as msa
    from services import permissions as perm
    from services import source_completion as sc

    tmp = Path(_smoke_env.SMOKE_TMP)
    db = Database(tmp / "rules.db")
    perm.bind(db)
    db.upsert_user("901", role="owner", display_name="مالک")
    db.upsert_user("903", role="manager", display_name="مدیر")
    db.upsert_user("902", role="responsible_officer", display_name="کاردان")
    for code in ("1203", "1206", "1800"):
        db.add_category_code(code, created_by="901")
    full = dict(work_order="1102010000", keyword="بتن", origin="داخلی", shared="خیر", critical_point=500,
                unit="Kg", casting_floor=0.1, billet_renovation=1.5, billet_patching=0.5,
                bloom_renovation=2, bloom_patching=1, slab_renovation=3, slab_patching=1.2,
                rate_group="G1", usage_location="اسلب", item_nature="CASTABLE")
    source = pd.DataFrame([
        dict(category_code="1203", id=A, product_name="نوآوران C85", quantity=100, priority=3, **full),
        dict(category_code="1203", id=B, product_name="رایان 85BT", quantity=50, priority=1, **full),
        dict(category_code="1206", id=C, product_name="", quantity=70, priority=2,
             **dict(full, item_nature="COATING")),
    ])
    ms.persist_primary_frame(db, source, bale_user_id="901")
    live0 = ms.load_primary_frame(db, bale_user_id="901")
    assert "item_nature" in live0.columns and set(live0["item_nature"]) == {"CASTABLE", "COATING"}

    files: dict[str, Path] = {}

    class FakeClient:
        def __init__(self) -> None:
            self.msgs: list[tuple] = []

        def download_file(self, file_id, dest):
            shutil.copy2(files[file_id], dest)
            return Path(dest)

        def send_message(self, chat_id, text, reply_markup=None, **_kw):
            self.msgs.append((str(chat_id), text, reply_markup))
            return {"ok": True, "message_id": len(self.msgs)}

        def __getattr__(self, name):
            return lambda *a, **k: {"ok": True}

    client = FakeClient()
    app = handlers_mod.BotApp(client, db)
    owner_msg = {"chat": {"id": 901}, "from": {"id": 901, "first_name": "مالک"}, "text": ""}
    off_msg = {"chat": {"id": 902}, "from": {"id": 902, "first_name": "کاردان"}, "text": ""}

    def stock_upload(msg: dict, fid: str, path: Path) -> list[tuple]:
        files[fid] = path
        n0 = len(client.msgs)
        app.on_pick_file_type(msg, "product_inventory", return_menu="upload")
        app.on_document(dict(msg, document={"file_id": fid, "file_name": path.name}))
        return client.msgs[n0:]

    stock_upload(owner_msg, "s1", _stock_xlsx(tmp / "s1.xlsx", [(1203, A, "نوآوران C85", 100),
                                                                 (1203, B, "رایان 85BT", 50), (1206, C, "", 70)]))
    before = ms.load_primary_frame(db, bale_user_id="901").set_index("id")
    n_pending0 = len(msa.list_pending(db))
    officer = db.get_user("902")
    can_upload = perm.can(officer, perm.UPLOAD_FILES) if hasattr(perm, "UPLOAD_FILES") else True
    up_msg, up_id = (off_msg, "902") if can_upload else (owner_msg, "901")
    out_msgs = stock_upload(up_msg, "s2", _stock_xlsx(tmp / "s2.xlsx", [
        (1203, A, "نام دیگر در فایل", 130), (1203, B, "رایان 85BT", 40), (1206, C, "نام از فایل", 70),
        (1203, NEW_OK, "قلم جدید", 9), (1999, NEW_UNK, "کد ناشناخته", 1), (1800, NEW_1800, "مازاد", 2)]))
    live = ms.load_primary_frame(db, bale_user_id="901").set_index("id")

    # (3) only «موجودی» changed on existing rows
    assert float(live.at[A, "quantity"]) == 130 and float(live.at[B, "quantity"]) == 40
    for iid in (A, B, C):
        for col in live.columns:
            if col == "quantity":
                continue
            a, b = live.at[iid, col], before.at[iid, col]
            same = (pd.isna(a) and pd.isna(b)) or str(a) == str(b)
            assert same, (iid, col, a, b)
    assert str(live.at[A, "product_name"]) == "نوآوران C85"
    assert pd.isna(live.at[C, "product_name"]) or str(live.at[C, "product_name"]).strip() == ""
    # (2) no 1800 / unknown code row without approval
    assert NEW_1800 not in live.index and NEW_UNK not in live.index
    pend = msa.list_pending(db)[n_pending0:]
    kinds = {p["kind"]: p for p in pend}
    assert "add_many" in kinds and "field_updates" in kinds, [p["kind"] for p in pend]
    add_req, fill_req = kinds["add_many"], kinds["field_updates"]
    ids_req = {r["id"] for r in add_req["record"]["rows"]}
    assert NEW_1800 in ids_req, ids_req  # unknown 4-digit codes are refused at extraction (⛔, as before)
    assert any(u["id"] == C and u["col"] == "product_name" and u["new"] == "نام از فایل"
               for u in fill_req["record"]["updates"]), fill_req["record"]
    # (4) new id with an existing code: auto-added with same-code values + id rule
    assert NEW_OK in live.index
    new = live.loc[NEW_OK]
    assert new["item_nature"] == "CASTABLE" and new["unit"] == "Kg" and new["shared"] == "خیر", new.to_dict()
    assert new["contractor_or_company"] == "پیمانکار", new["contractor_or_company"]
    assert float(new["quantity"]) == 9
    # notifications: uploader reply + every owner/manager (requests with ✅/❌, completion list)
    up_text = "\n".join(m[1] for m in out_msgs if m[0] == up_id)
    assert NEW_OK in up_text and "تکمیل رکوردهای جدید" in up_text, up_text[-1500:]
    for cid in ("901", "903"):
        got = [m for m in out_msgs if m[0] == cid]
        cbs = {b["callback_data"] for m in got if m[2] and m[2].get("inline_keyboard")
               for row in m[2]["inline_keyboard"] for b in row}
        assert f"msa|{add_req['id']}|ok" in cbs and f"msa|{fill_req['id']}|ok" in cbs, (cid, cbs)
        if cid != up_id:
            assert any("🆕" in m[1] and NEW_OK in m[1] for m in got), (cid, [m[1][:80] for m in got])
    pending_ids = {p["item_id"] for p in sc.list_pending(db)}
    assert NEW_OK in pending_ids, pending_ids
    item = [p for p in sc.list_pending(db) if p["item_id"] == NEW_OK][0]
    assert "item_nature" in item["prefilled"] and "priority" in item["missing"], item

    # officer cannot approve; owner ✅ applies add_many (1800 row) and the blank fill
    cq = {"id": "c1", "from": {"id": 902}, "message": {"message_id": 5, "chat": {"id": 902}},
          "data": f"msa|{add_req['id']}|ok"}
    app.handle_callback_query(cq)
    assert msa.get(db, add_req["id"])["status"] == "pending"
    app.handle_callback_query(dict(cq, **{"from": {"id": 901}, "message": {"message_id": 6, "chat": {"id": 901}}}))
    assert msa.get(db, add_req["id"])["status"] == "approved"
    live = ms.load_primary_frame(db, bale_user_id="901").set_index("id")
    assert NEW_1800 in live.index and str(live.at[NEW_1800, "category_code"]).zfill(4) == "1800"
    assert NEW_1800 in {p["item_id"] for p in sc.list_pending(db)}
    backups = list(Path(_smoke_env.SMOKE_TMP / "backups").rglob("*"))
    assert any(f"pre_request_{add_req['id']}" in str(p) for p in backups), backups[:5]
    app.handle_callback_query(dict(cq, **{"from": {"id": 903}, "message": {"message_id": 7, "chat": {"id": 903}},
                                          "data": f"msa|{fill_req['id']}|ok"}))
    assert msa.get(db, fill_req["id"])["status"] == "approved"
    live = ms.load_primary_frame(db, bale_user_id="901").set_index("id")
    assert live.at[C, "product_name"] == "نام از فایل"

    # «🆕 تکمیل رکوردهای جدید» (bot): list + callback opens the edit flow
    n0 = len(client.msgs)
    app.handle_message(dict(owner_msg, text=kb.BTN_MS_COMPLETE))
    lst = client.msgs[n0:]
    assert lst and NEW_OK in lst[-1][1], lst
    cbs = {b["callback_data"] for row in (lst[-1][2] or {}).get("inline_keyboard", []) for b in row}
    assert f"{sc.CB_PREFIX}{NEW_OK}" in cbs, cbs
    n0 = len(client.msgs)
    app.handle_callback_query({"id": "c9", "from": {"id": 901}, "message": {"message_id": 9, "chat": {"id": 901}},
                               "data": f"{sc.CB_PREFIX}{NEW_OK}"})
    assert any(NEW_OK in m[1] for m in client.msgs[n0:]), [m[1][:120] for m in client.msgs[n0:]]
    app._clear_analysis_pending("901")

    # edit to 1800 by a non-approver → request (record unchanged)
    assert ms.is_surplus_change({"category_code": "1800"}, {"category_code": "1203"})
    assert not ms.is_surplus_change({"category_code": "1203"}, {"category_code": "1800"})

    # monthly «محل استفاده» proposals never write directly
    upd = [{"id": A, "col": "usage_location", "old": "اسلب", "new": "اسلب، بیلت"}]
    r1 = msa.submit(db, db.get_user("901"), {"title": "محل استفاده از فایل مصرف ماهیانه", "updates": upd},
                    kind="field_updates")
    assert msa.supersede_pending(db, kind="field_updates", title="محل استفاده از فایل مصرف ماهیانه") >= 1
    assert msa.get(db, r1)["status"] == "rejected"
    assert ms.load_primary_frame(db, bale_user_id="901").set_index("id").at[A, "usage_location"] == "اسلب"

    # (web) completion card + edit marks done; edit to 1800 by the officer → request
    from fastapi.testclient import TestClient

    from web.app import create_app
    from web.auth_web import set_credential
    from web.deps import get_db

    wapp = create_app()
    wapp.dependency_overrides[get_db] = lambda: db
    set_credential(db, bale_user_id="901", username="own901", password="secret901")
    set_credential(db, bale_user_id="902", username="off902", password="secret902")
    wc = TestClient(wapp)
    assert wc.post("/login", data={"username": "own901", "password": "secret901"},
                   follow_redirects=False).status_code in (302, 303)
    page = wc.get("/settings/main-source")
    assert page.status_code == 200 and "تکمیل رکوردهای جدید" in page.text and NEW_OK in page.text, page.text[-500:]
    assert "ماهیت کالا" in page.text
    r = wc.post("/settings/main-source/edit", data={"lookup_id": NEW_OK, "priority": "2", "keyword": "قلم نو"})
    assert r.status_code == 200, r.text[-600:]
    assert NEW_OK not in {p["item_id"] for p in sc.list_pending(db)}
    assert int(float(ms.load_primary_frame(db, bale_user_id="901").set_index("id").at[NEW_OK, "priority"])) == 2
    dl = wc.get("/settings/main-source/download.xlsx")
    assert dl.status_code == 200
    from io import BytesIO

    hdr = [str(c) for c in pd.read_excel(BytesIO(dl.content), nrows=0).columns]
    assert any("ماهیت کالا" in h for h in hdr), hdr
    wc2 = TestClient(wapp)
    if perm.can(officer, perm.MAIN_SOURCE_EDIT):
        assert wc2.post("/login", data={"username": "off902", "password": "secret902"},
                        follow_redirects=False).status_code in (302, 303)
        n_req = len(msa.list_pending(db))
        r = wc2.post("/settings/main-source/edit", data={"lookup_id": B, "category_code": "1800"})
        assert r.status_code in (200, 400), r.status_code
        live = ms.load_primary_frame(db, bale_user_id="901").set_index("id")
        assert str(live.at[B, "category_code"]).zfill(4) == "1203", live.at[B, "category_code"]
        assert len(msa.list_pending(db)) == n_req + 1 and "درخواست" in r.text

        # full replacement by the officer → request; live unchanged until ✅
        full_x = tmp / "full_officer.xlsx"
        src_df = ms.load_primary_frame(db, bale_user_id="901")
        src_df = src_df[src_df["id"].astype(str) != C]
        from excel.processor import write_clean_excel

        write_clean_excel(src_df, full_x, "product_inventory")
        n_rows = len(ms.load_primary_frame(db, bale_user_id="901"))
        r = wc2.post("/settings/main-source/upload", files={"file": ("full.xlsx", full_x.read_bytes(),
                     "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
        assert r.status_code == 200, r.text[-600:]
        assert len(ms.load_primary_frame(db, bale_user_id="901")) == n_rows
        fr = [p for p in msa.list_pending(db) if p["kind"] == "full_replace"]
        assert fr, [p["kind"] for p in msa.list_pending(db)]
        req, text = msa.approve(db, fr[-1]["id"], db.get_user("901"))
        assert req and req["status"] == "approved", text
        assert C not in set(ms.load_primary_frame(db, bale_user_id="901")["id"].astype(str))
    print("smoke_v1720_source_rules OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
