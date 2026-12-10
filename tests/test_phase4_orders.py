# tests/test_phase4_orders.py
"""Phase 4: orders and mismatches. The guide's "Orders" acceptance tests, plus audit fixes C2, H1, H4, M7."""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.extensions import db
from app.models import File, Notification, Order, Product, StockLevel, StockMovement, User, UserRole
from app.storage import get_storage
from tests.conftest import ORIGIN, admin_sign_in, sign_in

API = "/api/v1"
OWNER, MUSA, ABDULLAHI = "+2348030001002", "+2348030001003", "+2348030001012"
HAUWA, SANI, FATIMA, GRACE = "+2348030001006", "+2348030001007", "+2348030001009", "+2348030001011"


def uid(phone):
    return db.session.execute(select(User.id).where(User.phone == phone, User.removed_at.is_(None))).scalar_one()


def products():
    return db.session.execute(select(Product).order_by(Product.id)).scalars().all()  # same order as order items


def kaduna(seeded):
    return seeded["warehouses"]["Kaduna"].id


def post(c, path, body=None):
    return c.post(API + path, json=body or {}, headers=ORIGIN)


def photo(app, c, kind, upload=True):
    r = post(c, "/uploads", {"kind": kind, "mime": "image/jpeg", "bytes": 120_000})
    assert r.status_code == 201, r.json
    if upload:  # stands in for the phone posting the file to storage
        with app.app_context():
            f = db.session.get(File, r.json["fileId"])
            get_storage().put(f.storage_key, 120_000, "image/jpeg")
    return r.json["fileId"]


def stock(wh, pid):
    db.session.expire_all()
    lv = db.session.get(StockLevel, (wh, pid))
    return lv.packs if lv else 0


@pytest.fixture
def po(app, seeded):
    return sign_in(app, ABDULLAHI)


@pytest.fixture
def sani(app, seeded):
    return sign_in(app, SANI)


def place(po, seeded, qty=(400, 300), driver=None):
    ps = products()
    body = {
        "warehouseId": str(kaduna(seeded)),
        "newDriver": driver or {"name": "Yusuf Bello", "phone": "0803 000 1005"},
        "items": [{"productId": str(ps[i].id), "qty": q} for i, q in enumerate(qty)],
    }
    r = post(po, "/orders", body)
    assert r.status_code == 201, r.json
    return r.json


def to_in_transit(app, po, seeded, **kw):
    o = place(po, seeded, **kw)
    assert post(po, f"/orders/{o['number']}/invoice", {"fileId": photo(app, po, "invoice")}).status_code == 200
    assert post(po, f"/orders/{o['number']}/depart").status_code == 200
    return o


def to_delivered(app, po, seeded, handed=None, counter=SANI, **kw):
    o = to_in_transit(app, po, seeded, **kw)
    items = [
        {"productId": i["productId"], "handed": (handed or {}).get(n, i["ordered"])} for n, i in enumerate(o["items"])
    ]
    r = post(po, f"/orders/{o['number']}/arrive", {"items": items, "counterId": str(uid(counter))})
    assert r.status_code == 200, r.json
    return r.json


def counted_body(o, counted):
    return [{"productId": i["productId"], "counted": counted.get(n, i["handed"])} for n, i in enumerate(o["items"])]


def to_review(app, po, sani, seeded, short=12, handed=None):
    o = to_delivered(app, po, seeded, handed=handed)
    r = post(
        sani,
        f"/orders/{o['number']}/count",
        {
            "items": counted_body(o, {0: o["items"][0]["handed"] - short}),
            "reason": "Damaged in transit",
            "fileId": photo(app, sani, "damage"),
        },
    )
    assert r.status_code == 200 and r.json["status"] == "review", r.json
    return r.json


# ---- Placing ----


def test_place_order_numbers_and_notifies(app, po, seeded):
    o = place(po, seeded)
    assert o["number"] == "KDB-0001" and o["status"] == "assigned" and o["totals"]["ordered"] == 700
    assert place(po, seeded, driver={"name": "Yusuf Bello", "phone": "08030001005"})["number"] == "KDB-0002"
    notified = {
        n.user_id for n in db.session.execute(select(Notification).where(Notification.kind == "order")).scalars()
    }
    assert notified == {uid(SANI), uid(FATIMA), uid(OWNER)}  # Kaduna's managers and the Owner, not the PO
    assert len(po.get(f"{API}/drivers").json["items"]) == 2  # seeded driver reused by phone, not duplicated


def test_place_order_validation(app, po, seeded):
    ps = products()
    base = {"warehouseId": str(kaduna(seeded)), "newDriver": {"name": "D", "phone": "08030009999"}}
    assert post(po, "/orders", {**base, "items": []}).status_code == 400
    assert post(po, "/orders", {**base, "items": [{"productId": str(ps[0].id), "qty": 0}]}).status_code == 400
    dup = [{"productId": str(ps[0].id), "qty": 1}] * 2
    assert post(po, "/orders", {**base, "items": dup}).status_code == 400
    assert (
        post(
            po, "/orders", {"warehouseId": str(kaduna(seeded)), "items": [{"productId": str(ps[0].id), "qty": 1}]}
        ).status_code
        == 400
    )


# ---- Invoice and photos ----


def test_invoice_needs_a_real_photo(app, po, seeded):
    o = place(po, seeded)
    ref = f"/orders/{o['number']}/invoice"
    assert post(po, ref, {}).status_code == 400
    assert post(po, ref, {"fileId": photo(app, po, "invoice", upload=False)}).status_code == 400  # not uploaded
    assert post(po, ref, {"fileId": photo(app, po, "receipt")}).status_code == 400  # wrong kind
    musa = sign_in(app, MUSA)
    assert post(po, ref, {"fileId": photo(app, musa, "invoice")}).status_code == 400  # someone else's
    fid = photo(app, po, "invoice")
    r = post(po, ref, {"fileId": fid})
    assert r.status_code == 200 and r.json["status"] == "invoiced"
    o2 = place(po, seeded)
    assert post(po, f"/orders/{o2['number']}/invoice", {"fileId": fid}).status_code == 400  # one photo, one record


def test_upload_rules(app, po, seeded):
    assert post(po, "/uploads", {"kind": "invoice", "mime": "image/svg+xml", "bytes": 10}).status_code == 400
    assert post(po, "/uploads", {"kind": "invoice", "mime": "image/jpeg", "bytes": 9_000_000}).status_code == 400
    assert post(po, "/uploads", {"kind": "damage", "mime": "image/jpeg", "bytes": 10}).status_code == 403


def test_order_photo_visible_only_to_those_who_see_the_order(app, po, seeded):
    o = place(po, seeded)
    fid = photo(app, po, "invoice")
    assert sign_in(app, OWNER).get(f"{API}/files/{fid}").status_code == 404  # not attached yet: uploader only
    assert po.get(f"{API}/files/{fid}").status_code == 200
    post(po, f"/orders/{o['number']}/invoice", {"fileId": fid})
    assert sign_in(app, OWNER).get(f"{API}/files/{fid}").status_code == 200
    assert sign_in(app, SANI).get(f"{API}/files/{fid}").status_code == 200  # Kaduna manager
    assert sign_in(app, HAUWA).get(f"{API}/files/{fid}").status_code == 404  # Maiduguri manager
    assert sign_in(app, GRACE).get(f"{API}/files/{fid}").status_code == 404  # POS can't see orders


# ---- Trip steps ----


def test_another_po_cannot_run_someone_elses_trip(app, po, seeded):
    o = place(po, seeded)
    musa = sign_in(app, MUSA)
    r = post(musa, f"/orders/{o['number']}/invoice", {"fileId": photo(app, musa, "invoice")})
    assert r.status_code == 403 and r.json["error"]["code"] == "NOT_YOUR_DECISION"
    o = to_in_transit(app, po, seeded)
    items = [{"productId": i["productId"], "handed": i["ordered"]} for i in o["items"]]
    assert post(musa, f"/orders/{o['number']}/arrive", {"items": items, "counterId": str(uid(SANI))}).status_code == 403
    assert post(musa, f"/orders/{o['number']}/depart").status_code == 403


def test_depart_twice_is_stale(app, po, seeded):
    o = to_in_transit(app, po, seeded)
    r = post(po, f"/orders/{o['number']}/depart")
    assert r.status_code == 409 and r.json["error"]["code"] == "STALE_STATE"


def test_depart_sets_eta_and_notifies_with_driver(app, po, seeded):
    o = to_in_transit(app, po, seeded)
    detail = po.get(f"{API}/orders/{o['number']}").json
    eta = datetime.fromisoformat(detail["milestones"]["eta"])
    assert timedelta(days=1, hours=23) < eta - datetime.now(UTC) <= timedelta(days=2)
    road = db.session.execute(select(Notification).where(Notification.kind == "road")).scalars().all()
    assert road and all("Yusuf Bello" in n.text and "+2348030001005" in n.text for n in road)


def test_delay_reason_must_be_from_the_list(app, po, seeded):
    o = to_in_transit(app, po, seeded)
    assert post(po, f"/orders/{o['number']}/delay", {"reason": "Lazy driver"}).status_code == 400
    assert post(po, f"/orders/{o['number']}/delay", {"reason": "Truck breakdown"}).status_code == 200


def test_arrive_short_alerts_owner(app, po, seeded):
    to_delivered(app, po, seeded, handed={0: 390})
    alerts = (
        db.session.execute(select(Notification).where(Notification.kind == "alert", Notification.user_id == uid(OWNER)))
        .scalars()
        .all()
    )
    assert any("10 fewer packs" in n.text for n in alerts)


def test_arrive_validation(app, po, seeded):
    o = to_in_transit(app, po, seeded)
    too_many = [{"productId": i["productId"], "handed": i["ordered"] + 1} for i in o["items"]]
    assert (
        post(po, f"/orders/{o['number']}/arrive", {"items": too_many, "counterId": str(uid(SANI))}).status_code == 400
    )
    missing = [{"productId": o["items"][0]["productId"], "handed": 1}]
    assert post(po, f"/orders/{o['number']}/arrive", {"items": missing, "counterId": str(uid(SANI))}).status_code == 400
    ok = [{"productId": i["productId"], "handed": i["ordered"]} for i in o["items"]]
    wrong_wh = post(po, f"/orders/{o['number']}/arrive", {"items": ok, "counterId": str(uid(HAUWA))})
    assert wrong_wh.status_code == 400  # Maiduguri manager can't count a Kaduna order


def test_po_who_is_also_manager_cannot_be_counter_of_own_order(app, seeded):
    a = db.session.execute(select(User).where(User.phone == ABDULLAHI)).scalar_one()
    a.role_rows.append(UserRole(role="manager"))
    a.warehouse_id = kaduna(seeded)
    db.session.commit()
    po = sign_in(app, ABDULLAHI, role="po")
    o = to_in_transit(app, po, seeded)
    ok = [{"productId": i["productId"], "handed": i["ordered"]} for i in o["items"]]
    r = post(po, f"/orders/{o['number']}/arrive", {"items": ok, "counterId": str(a.id)})
    assert r.status_code == 400
    assert str(a.id) not in {c["id"] for c in po.get(f"{API}/orders/{o['number']}/counters").json["items"]}


def test_cancel_only_before_departure(app, po, seeded):
    o = place(po, seeded)
    assert post(po, f"/orders/{o['number']}/cancel", {"reason": ""}).status_code == 400
    r = post(po, f"/orders/{o['number']}/cancel", {"reason": "Supplier out of stock"})
    assert r.status_code == 200 and r.json["status"] == "cancelled"
    o2 = to_in_transit(app, po, seeded)
    assert post(po, f"/orders/{o2['number']}/cancel", {"reason": "Too late"}).status_code == 409


# ---- Counting ----


def test_count_all_match_receives_and_adds_stock(app, po, sani, seeded):
    o = to_delivered(app, po, seeded)
    ps = [i["productId"] for i in o["items"]]
    r = post(sani, f"/orders/{o['number']}/count", {"items": counted_body(o, {})})
    assert r.status_code == 200 and r.json["status"] == "received"
    assert stock(kaduna(seeded), ps[0]) == 400 and stock(kaduna(seeded), ps[1]) == 300
    rows = db.session.execute(select(StockMovement.kind, StockMovement.delta).order_by(StockMovement.id)).all()
    assert rows == [("delivery", 400), ("delivery", 300)] or sorted(rows) == [("delivery", 300), ("delivery", 400)]
    notified = {
        n.user_id for n in db.session.execute(select(Notification).where(Notification.kind == "received")).scalars()
    }
    assert notified == {uid(ABDULLAHI), uid(OWNER)}
    task = db.session.execute(
        select(Notification).where(Notification.user_id == uid(SANI), Notification.kind == "delivered")
    ).scalar_one()
    assert task.done_label == "Counted"


def test_only_the_chosen_counter_counts(app, po, seeded):
    o = to_delivered(app, po, seeded)
    body = {"items": counted_body(o, {})}
    assert post(sign_in_fatima(app), f"/orders/{o['number']}/count", body).status_code == 403  # same WH, not chosen
    assert post(sign_in(app, HAUWA), f"/orders/{o['number']}/count", body).status_code == 404  # other WH
    assert post(po, f"/orders/{o['number']}/count", body).status_code == 403


def test_count_short_needs_reason_and_photo(app, po, sani, seeded):
    o = to_delivered(app, po, seeded)
    short = counted_body(o, {0: 388})
    r = post(sani, f"/orders/{o['number']}/count", {"items": short})
    assert r.status_code == 400 and r.json["error"]["code"] == "VALIDATION"
    r = post(sani, f"/orders/{o['number']}/count", {"items": short, "reason": "Damaged in transit"})
    assert r.status_code == 400
    over = counted_body(o, {0: 401})
    assert post(sani, f"/orders/{o['number']}/count", {"items": over}).status_code == 400


def test_count_short_goes_to_review_without_stock(app, po, sani, seeded):
    o = to_review(app, po, sani, seeded)
    assert stock(kaduna(seeded), o["items"][0]["productId"]) == 0
    assert db.session.execute(select(StockMovement)).first() is None
    task = db.session.execute(
        select(Notification).where(Notification.user_id == uid(ABDULLAHI), Notification.kind == "alert")
    ).scalar_one()
    assert "Review the mismatch" in task.text
    info = db.session.execute(
        select(Notification).where(Notification.user_id == uid(OWNER), Notification.kind == "alert")
    ).scalar_one()
    assert "Waiting" in info.text
    assert o["review"]["shortAfterHandover"] == 12 and o["review"]["decidedBy"] == "po"
    assert po.get(f"{API}/orders/{o['number']}").json["can"]["decideMismatch"] is True


def test_nobody_else_can_decide_the_mismatch(app, po, sani, seeded):
    o = to_review(app, po, sani, seeded)
    body = {"decision": "accept"}
    for c, codes in [
        (sign_in(app, OWNER), {"NOT_YOUR_DECISION"}),
        (admin_sign_in(app, MUSA), {"FORBIDDEN"}),
        (sani, {"FORBIDDEN"}),
        (sign_in(app, MUSA), {"NOT_YOUR_DECISION"}),
    ]:
        r = post(c, f"/orders/{o['number']}/review", body)
        assert r.status_code == 403 and r.json["error"]["code"] in codes


def test_accept_adds_counted_packs_only(app, po, sani, seeded):
    o = to_review(app, po, sani, seeded)
    r = post(po, f"/orders/{o['number']}/review", {"decision": "accept", "note": "Truck was damaged"})
    assert r.status_code == 200 and r.json["status"] == "received"
    assert stock(kaduna(seeded), o["items"][0]["productId"]) == 388
    assert stock(kaduna(seeded), o["items"][1]["productId"]) == 300
    m = db.session.execute(select(StockMovement).where(StockMovement.delta == 388)).scalar_one()
    assert m.requested_by == uid(SANI) and m.approved_by == uid(ABDULLAHI)
    task = db.session.execute(
        select(Notification).where(Notification.user_id == uid(ABDULLAHI), Notification.kind == "alert")
    ).scalar_one()
    assert task.done_label == "Accepted"


def test_recount_clears_counts_and_asks_counter_again(app, po, sani, seeded):
    o = to_review(app, po, sani, seeded)
    r = post(po, f"/orders/{o['number']}/review", {"decision": "recount"})
    assert r.status_code == 200 and r.json["status"] == "delivered"
    assert all(i["counted"] is None for i in r.json["items"]) and r.json["review"] is None
    again = db.session.execute(
        select(Notification).where(Notification.user_id == uid(SANI), Notification.text.like("Count % again%"))
    ).scalar_one()
    assert again.kind == "delivered"
    assert any(e["type"] == "recount" for e in r.json["events"])
    r = post(sani, f"/orders/{o['number']}/count", {"items": counted_body(r.json, {})})
    assert r.json["status"] == "received"


def test_removed_placer_lets_another_po_decide(app, po, sani, seeded):
    o = to_review(app, po, sani, seeded)
    admin = admin_sign_in(app, MUSA)
    assert admin.delete(f"{API}/users/{uid(ABDULLAHI)}", headers=ORIGIN).status_code == 200
    musa_po = sign_in(app, MUSA)
    r = post(musa_po, f"/orders/{o['number']}/review", {"decision": "accept"})
    assert r.status_code == 200 and r.json["status"] == "received"


def test_two_accepts_at_once_add_stock_once(app, po, sani, seeded):
    o = to_review(app, po, sani, seeded)
    clients = [po, sign_in(app, ABDULLAHI)]
    barrier, codes = threading.Barrier(2), []

    def go(c):
        barrier.wait()
        codes.append(post(c, f"/orders/{o['number']}/review", {"decision": "accept"}).status_code)

    ts = [threading.Thread(target=go, args=(c,)) for c in clients]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [200, 409]
    assert stock(kaduna(seeded), o["items"][0]["productId"]) == 388


# ---- Audit fixes: handover shortage (H1) and stuck counter (M7) ----


def test_handover_shortage_is_decided_by_the_po_and_the_owner_is_told(app, po, sani, seeded):
    o = to_review(app, po, sani, seeded, short=0, handed={0: 390})  # driver short by 10, count matches handover
    assert o["review"]["decidedBy"] == "po" and o["review"]["shortAtHandover"] == 10
    owner = sign_in(app, OWNER)
    assert owner.get(f"{API}/orders?needs_me=true").json["items"] == []
    r = post(owner, f"/orders/{o['number']}/review", {"decision": "accept"})
    assert r.status_code == 403
    told = db.session.execute(
        select(Notification).where(Notification.user_id == uid(OWNER), Notification.order_id == o["id"])
    ).scalars()
    assert any("Waiting for the PO" in n.text for n in told)
    assert po.get(f"{API}/orders?needs_me=true").json["items"][0]["number"] == o["number"]
    r = post(po, f"/orders/{o['number']}/review", {"decision": "accept"})
    assert r.status_code == 200 and stock(kaduna(seeded), o["items"][0]["productId"]) == 390


def test_placer_can_choose_a_new_counter(app, po, seeded):
    o = to_delivered(app, po, seeded)
    admin = admin_sign_in(app, MUSA)
    admin.delete(f"{API}/users/{uid(SANI)}", headers=ORIGIN)  # the counter leaves
    assert post(po, f"/orders/{o['number']}/counter", {"counterId": str(uid(HAUWA))}).status_code == 400
    r = post(po, f"/orders/{o['number']}/counter", {"counterId": str(uid(FATIMA))})
    assert r.status_code == 200 and r.json["counter"]["name"] == "Fatima Garba"
    r = post(sign_in_fatima(app), f"/orders/{o['number']}/count", {"items": counted_body(o, {})})
    assert r.json["status"] == "received"


def sign_in_fatima(app):
    u = db.session.execute(select(User).where(User.phone == FATIMA)).scalar_one()
    u.joined_at = datetime.now(UTC)
    db.session.commit()
    return sign_in(app, FATIMA)


# ---- Reading and access ----


def test_admin_gets_403_on_every_order_endpoint(app, po, seeded):
    o = place(po, seeded)
    admin = admin_sign_in(app, MUSA)
    calls = [admin.get(f"{API}/orders"), admin.get(f"{API}/orders/{o['number']}"), post(admin, "/orders", {})]
    for action in ("invoice", "depart", "delay", "arrive", "count", "review", "cancel", "counter"):
        calls.append(post(admin, f"/orders/{o['number']}/{action}", {}))
    assert {r.status_code for r in calls} == {403}


def test_order_visibility_by_role(app, po, seeded):
    o = place(po, seeded)
    assert sign_in(app, HAUWA).get(f"{API}/orders/{o['number']}").status_code == 404
    assert sign_in(app, HAUWA).get(f"{API}/orders").json["items"] == []
    assert len(sign_in(app, SANI).get(f"{API}/orders").json["items"]) == 1
    assert sign_in(app, GRACE).get(f"{API}/orders").status_code == 403
    assert sign_in(app, OWNER).get(f"{API}/orders/{o['id']}").status_code == 200


def test_order_detail_shape_and_paging(app, po, seeded):
    for _ in range(3):
        place(po, seeded)
    d = po.get(f"{API}/orders/KDB-0001").json
    for key in (
        "number",
        "status",
        "warehouse",
        "driver",
        "placedBy",
        "milestones",
        "items",
        "totals",
        "files",
        "events",
        "can",
    ):
        assert key in d
    assert d["can"]["uploadInvoice"] is True and d["can"]["depart"] is False
    page1 = po.get(f"{API}/orders?limit=2").json
    page2 = po.get(f"{API}/orders?limit=2&cursor={page1['nextCursor']}").json
    assert [o["number"] for o in page1["items"] + page2["items"]] == ["KDB-0003", "KDB-0002", "KDB-0001"]
    assert po.get(f"{API}/orders?status=received").json["items"] == []


def test_every_action_is_in_the_activity_log_and_audit(app, po, sani, seeded):
    from app.models import AuditLog

    o = to_review(app, po, sani, seeded)
    post(po, f"/orders/{o['number']}/review", {"decision": "accept"})
    events = [e["type"] for e in po.get(f"{API}/orders/{o['number']}").json["events"]]
    assert events == ["placed", "invoice", "departed", "arrived", "mismatch", "accepted"]
    actions = {a.action for a in db.session.execute(select(AuditLog)).scalars()}
    assert {
        "order.place",
        "order.invoice",
        "order.depart",
        "order.arrive",
        "order.count",
        "order.mismatch.accept",
    } <= actions
    order = db.session.execute(select(Order)).scalar_one()
    assert order.version == 6
