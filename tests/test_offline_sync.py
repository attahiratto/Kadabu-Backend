"""Offline mode: POST /sync takes the actions a phone recorded without network.

Rules confirmed with Faiz (10 Dec 2026): only some actions work offline; a batch sent twice is
recorded once; an offline sale with too little stock on record is kept and flagged for the POs;
actions older than 3 days are refused; the person and the POs are told about rejections.
"""

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.auth.sessions import now
from app.extensions import db
from app.models import (
    ExpenseClaim,
    ExpenseType,
    File,
    Notification,
    Product,
    Sale,
    SpotCheck,
    StockLevel,
    StockMovement,
    StockRequest,
    SyncReceipt,
    User,
)
from app.services.stock import Movement, ledger_differences, move_stock
from app.storage import get_storage
from tests.conftest import ORIGIN, sign_in

API = "/api/v1"
OWNER, MUSA, ABDULLAHI = "+2348030001002", "+2348030001003", "+2348030001012"
SANI, GRACE = "+2348030001007", "+2348030001011"


def uid(phone):
    return db.session.execute(select(User.id).where(User.phone == phone)).scalar_one()


def products():
    return db.session.execute(select(Product).order_by(Product.name)).scalars().all()


def post(c, path, body=None):
    return c.post(API + path, json=body or {}, headers=ORIGIN)


def level(wh, p):
    db.session.expire_all()
    lv = db.session.get(StockLevel, (wh, p))
    return lv.packs if lv else 0


def photo(app, c, kind, ref=None):
    body = {"kind": kind, "mime": "image/jpeg", "bytes": 90_000}
    if ref:
        body["clientRef"] = ref
    r = post(c, "/uploads", body)
    assert r.status_code in (200, 201), r.json
    with app.app_context():
        f = db.session.get(File, r.json["fileId"])
        get_storage().put(f.storage_key, 90_000, "image/jpeg")
    return r.json["fileId"]


_n = iter(range(1, 100_000))


def ref(prefix="off"):
    return f"{prefix}-{next(_n):06d}"


def item(kind, body, at=None, client_ref=None):
    return {"clientRef": client_ref or ref(), "kind": kind, "recordedAt": (at or now()).isoformat(), "body": body}


def sync(c, *items):
    r = post(c, "/sync", {"items": list(items)})
    assert r.status_code == 200, r.json
    return r.json["results"]


def sale(qty=10, product=0):
    p = products()[product]
    return {
        "items": [{"productId": str(p.id), "qty": qty}],
        "payMode": "full",
        "payment": {"amount": p.price_naira * qty, "method": "cash"},
    }


@pytest.fixture
def kad(seeded):
    wh = seeded["warehouses"]["Kaduna"].id
    move_stock([Movement(wh, p.id, 100, "opening") for p in products()])
    db.session.commit()
    return wh


@pytest.fixture
def grace(app, seeded):
    return sign_in(app, GRACE)


@pytest.fixture
def po(app, seeded):
    return sign_in(app, ABDULLAHI)


@pytest.fixture
def sani(app, seeded):
    return sign_in(app, SANI)


# ---- Sales ----


def test_offline_sale_keeps_its_real_time_and_a_retry_records_nothing_twice(grace, kad):
    at = now() - timedelta(hours=5)
    it = item("sale", sale(qty=10), at=at)
    [res] = sync(grace, it)
    assert res["status"] == "accepted", res
    assert res["result"]["number"] == "S-1001" and res["result"]["at"].startswith(at.isoformat()[:19])
    s = db.session.execute(select(Sale)).scalar_one()
    assert s.synced_at is not None and s.client_ref == it["clientRef"]
    assert level(kad, products()[0].id) == 90
    # The network dropped before the phone got the answer: it sends the same batch again.
    assert sync(grace, it) == [res]
    assert db.session.query(Sale).count() == 1 and level(kad, products()[0].id) == 90
    assert db.session.query(SyncReceipt).count() == 1


def test_same_reference_with_a_different_action_is_refused(grace, kad):
    it = item("sale", sale(qty=10))
    sync(grace, it)
    [res] = sync(grace, {**it, "body": sale(qty=11)})
    assert res["status"] == "rejected" and res["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert db.session.query(Sale).count() == 1 and level(kad, products()[0].id) == 90


def test_offline_sale_with_too_little_stock_is_kept_flagged_and_the_pos_are_told(app, grace, kad):
    p = products()[0]
    at = now()
    # While Grace's phone was offline, 95 packs were sold online.
    r = post(sign_in(app, GRACE), "/sales", {"clientRef": ref("online"), **sale(qty=95)})
    assert r.status_code == 201, r.json
    [res] = sync(grace, item("sale", sale(qty=10), at=at))
    assert res["status"] == "flagged", res
    assert "5 packs short" in res["flag"]
    assert level(kad, p.id) == 0  # never below zero
    short = db.session.execute(select(StockMovement).where(StockMovement.kind == "shortfall")).scalar_one()
    assert short.delta == 5 and short.sale_id is not None
    assert ledger_differences() == []
    told = db.session.execute(select(Notification).where(Notification.sale_id == short.sale_id)).scalars().all()
    assert {n.user_id for n in told if n.kind == "stock"} == {uid(MUSA), uid(ABDULLAHI)}
    mine = db.session.execute(
        select(Notification).where(Notification.user_id == uid(GRACE), Notification.kind == "sync")
    ).scalar_one()
    assert "a PO will check it" in mine.text


def test_online_sale_over_stock_is_still_refused(app, grace, kad):
    r = post(grace, "/sales", {"clientRef": ref("online"), **sale(qty=101)})
    assert r.status_code == 409 and r.json["error"]["code"] == "INSUFFICIENT_STOCK"
    assert level(kad, products()[0].id) == 100


def test_offline_sale_counts_on_the_day_it_happened(app, grace, kad):
    sync(grace, item("sale", sale(qty=1), at=now() - timedelta(days=2)))
    owner = sign_in(app, OWNER)
    r = owner.get(API + "/reports/sales-today", headers=ORIGIN)
    assert r.status_code == 200 and r.json["totals"]["sales"] == 0 and r.json["totals"]["collected"] == 0, r.json
    sync(grace, item("sale", sale(qty=1)))
    r = owner.get(API + "/reports/sales-today", headers=ORIGIN)
    assert r.json["totals"]["sales"] == 1, r.json


# ---- What can't be done offline, and the 3-day limit ----


def test_rejections_are_saved_told_and_never_block_the_rest(grace, kad):
    good = item("sale", sale(qty=1))
    results = sync(
        grace,
        item("sale_void", {"reason": "x"}),
        item("sale", sale(qty=1), at=now() - timedelta(days=3, minutes=1)),
        item("sale", sale(qty=1), at=now() + timedelta(minutes=10)),
        item("loss", {"productId": str(products()[0].id), "packs": 1, "reason": "Expired"}),
        item("sale", {"items": [], "payMode": "full"}),
        good,
    )
    codes = [r.get("error", {}).get("code") for r in results]
    assert codes == ["NEEDS_NETWORK", "TOO_OLD", "CLOCK_AHEAD", "FORBIDDEN", "VALIDATION", None]
    assert results[-1]["status"] == "accepted"
    assert db.session.query(Sale).count() == 1
    assert db.session.query(SyncReceipt).filter_by(status="rejected").count() == 5
    told = db.session.execute(select(Notification).where(Notification.kind == "sync")).scalars().all()
    assert {n.user_id for n in told} == {uid(GRACE), uid(MUSA), uid(ABDULLAHI)}
    assert sum(1 for n in told if n.user_id == uid(GRACE)) == 5


def test_a_rejected_action_sent_again_gets_the_same_answer(grace, kad):
    it = item("sale", sale(qty=1), at=now() - timedelta(days=4))
    first = sync(grace, it)
    assert sync(grace, it) == first
    assert db.session.query(SyncReceipt).count() == 1


def test_batch_rules(app, grace, kad):
    it = item("sale", sale(qty=1))
    r = post(grace, "/sync", {"items": [it, it]})
    assert r.status_code == 400
    r = app.test_client().post(API + "/sync", json={"items": [it]}, headers=ORIGIN)
    assert r.status_code == 401
    r = post(grace, "/sync", {"items": [item("sale", sale()) for _ in range(51)]})
    assert r.status_code == 400


# ---- Counts and spot checks use the stock as it was when counted ----


def all_counted(c=None):
    return [{"productId": str(p.id), "counted": (c or {}).get(p.id, 100)} for p in products()]


def test_offline_spot_check_compares_with_stock_at_count_time(app, po, kad):
    p = products()[0]
    counted_at = now()
    r = post(sign_in(app, GRACE), "/sales", {"clientRef": ref("online"), **sale(qty=10)})  # after the count
    assert r.status_code == 201
    chk = item("spot_check", {"warehouseId": str(kad), "items": all_counted()}, at=counted_at)
    apply = item("spot_check_apply", {"checkRef": chk["clientRef"]})
    res = sync(po, chk, apply)
    assert [x["status"] for x in res] == ["accepted", "accepted"], res
    assert res[0]["result"]["differences"] == 0  # 100 counted = 100 on record at the time
    assert res[1]["result"]["appliedAt"]
    assert level(kad, p.id) == 90


def test_offline_spot_check_apply_counts_if_pressed_within_24_hours(app, po, kad):
    [chk] = sync(po, item("spot_check", {"warehouseId": str(kad), "items": all_counted({products()[0].id: 96})}))
    db.session.execute(update(SpotCheck).values(created_at=now() - timedelta(hours=25)))
    db.session.commit()
    cid = chk["result"]["id"]
    late = post(po, f"/spot-checks/{cid}/apply")
    assert late.status_code == 409  # online, now: too late
    [res] = sync(po, item("spot_check_apply", {"checkId": cid}, at=now() - timedelta(hours=2)))
    assert res["status"] == "accepted", res  # pressed offline 23 hours after the count
    assert level(kad, products()[0].id) == 96


def test_offline_stock_count_uses_stock_at_count_time(app, sani, kad):
    p = products()[0]
    counted_at = now()
    assert post(sign_in(app, GRACE), "/sales", {"clientRef": ref("online"), **sale(qty=10)}).status_code == 201
    body = {
        "items": [{"productId": str(p.id), "counted": 98}],
        "reason": "Stock missing",
        "note": "Counted the back room",
    }
    [res] = sync(sani, item("stock_count", body, at=counted_at))
    assert res["status"] == "accepted", res
    req = db.session.execute(select(StockRequest)).scalar_one()
    assert res["result"]["id"] == str(req.id)
    assert res["result"]["lines"][0]["delta"] == -2  # 98 counted against 100 at the time, not 90


# ---- Deliveries, losses and photos ----


def test_handover_and_count_of_a_delivery_offline(app, po, sani, seeded, kad):
    ps = products()
    o = post(
        po,
        "/orders",
        {
            "warehouseId": str(kad),
            "newDriver": {"name": "Yusuf Bello", "phone": "0803 000 1005"},
            "items": [{"productId": str(ps[0].id), "qty": 40}],
        },
    ).json
    assert post(po, f"/orders/{o['number']}/invoice", {"fileId": photo(app, po, "invoice")}).status_code == 200
    assert post(po, f"/orders/{o['number']}/depart").status_code == 200
    items = [{"productId": str(ps[0].id), "handed": 40}]
    [res] = sync(po, item("order_arrive", {"order": o["number"], "items": items, "counterId": str(uid(SANI))}))
    assert res["status"] == "accepted" and res["result"]["status"] == "delivered", res
    counted = [{"productId": str(ps[0].id), "counted": 40}]
    [res] = sync(sani, item("order_count", {"order": o["number"], "items": counted}))
    assert res["status"] == "accepted" and res["result"]["status"] == "received", res
    assert level(kad, ps[0].id) == 140


def test_offline_loss_with_a_photo_uploaded_later(app, po, sani, kad):
    pref = ref("photo")
    fid = photo(app, sani, "damage", ref=pref)
    again = post(sani, "/uploads", {"kind": "damage", "mime": "image/jpeg", "bytes": 90_000, "clientRef": pref})
    assert again.status_code == 200 and again.json["fileId"] == fid  # a retried upload makes no copy
    clash = post(sani, "/uploads", {"kind": "damage", "mime": "image/png", "bytes": 90_000, "clientRef": pref})
    assert clash.status_code == 409
    body = {"productId": str(products()[0].id), "packs": 3, "reason": "Damaged in store", "fileId": fid}
    [res] = sync(sani, item("loss", body))
    assert res["status"] == "accepted", res
    assert db.session.query(StockRequest).count() == 1
    used = post(sani, "/uploads", {"kind": "damage", "mime": "image/jpeg", "bytes": 90_000, "clientRef": pref})
    assert used.json["fileId"] == fid and used.json["upload"] is None


def test_expense_claims_and_delay_reports_need_network(app, po, kad):
    et = db.session.execute(select(ExpenseType).order_by(ExpenseType.name)).scalars().first()
    results = sync(
        po,
        item("expense", {"typeId": str(et.id), "amount": 15_000}),
        item("delay", {"order": "KDB-0001", "reason": "Heavy traffic"}),
    )
    assert [r["error"]["code"] for r in results] == ["NEEDS_NETWORK", "NEEDS_NETWORK"]
    assert db.session.query(ExpenseClaim).count() == 0


def test_a_receipt_belongs_to_the_person_who_sent_it(app, grace, kad):
    it = item("sale", sale(qty=1))
    sync(grace, it)
    assert db.session.execute(select(func.count()).select_from(SyncReceipt)).scalar_one() == 1
    r = db.session.execute(select(SyncReceipt)).scalar_one()
    assert r.user_id == uid(GRACE) and r.kind == "sale" and r.entity_id is not None
