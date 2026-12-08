"""Phase 7: the bell, task buttons, badges, Web Push and the Owner's reports.

The guide's "Notifications" acceptance tests, plus push safety (known push services only,
nothing pushed for work that rolled back, dead subscriptions removed).
"""

import json
import uuid

import pytest
from sqlalchemy import select

from app import push
from app.extensions import db
from app.models import Notification, Product, PushSubscription, User
from tests.conftest import ORIGIN, sign_in
from tests.test_phase4_orders import place, to_review
from tests.test_phase5_stock_requests import loss, opening, products

API = "/api/v1"
OWNER, MUSA, ABDULLAHI = "+2348030001002", "+2348030001003", "+2348030001012"
SANI, GRACE = "+2348030001007", "+2348030001011"
FCM = "https://fcm.googleapis.com/fcm/send/abc123"
KEYS = {"p256dh": "fake-browser-public-key", "auth": "fake-auth-value"}  # placeholders; sending is stubbed


def uid(phone):
    return db.session.execute(select(User.id).where(User.phone == phone)).scalar_one()


def post(c, path, body=None):
    return c.post(API + path, json=body or {}, headers=ORIGIN)


@pytest.fixture
def po(app, seeded):
    return sign_in(app, ABDULLAHI)


@pytest.fixture
def sani(app, seeded):
    return sign_in(app, SANI)


@pytest.fixture
def pushes(app, monkeypatch):
    """Switch push on with test keys and record what would be sent."""
    sent = []
    monkeypatch.setitem(app.config, "VAPID_PUBLIC_KEY", "BPublicKeyForTests")
    monkeypatch.setitem(app.config, "VAPID_PRIVATE_KEY", "private-key-for-tests")
    monkeypatch.setitem(app.config, "VAPID_SUBJECT", "mailto:ops@example.com")
    monkeypatch.setattr(
        push, "webpush_call", lambda sub, payload, key, subj: sent.append((sub["endpoint"], json.loads(payload)))
    )
    return sent


# ---- The guide's acceptance tests ----


def test_the_person_who_caused_an_event_is_never_notified(app, po, sani, seeded):
    to_review(app, po, sani, seeded)
    opening(seeded["warehouses"]["Kaduna"].id, {products()[0].id: 50})
    loss(app, sani, products()[0].id)
    rows = db.session.execute(select(Notification)).scalars().all()
    assert len(rows) > 5
    assert all(n.user_id != n.actor_id for n in rows)


def test_accepting_from_the_order_screen_marks_the_task_done(app, po, sani, seeded):
    o = to_review(app, po, sani, seeded)
    (item,) = [x for x in po.get(f"{API}/notifications").json["items"] if x["kind"] == "alert"]
    assert item["link"]["buttons"] == ["reviewMismatch"] and item["doneLabel"] is None
    assert post(po, f"/orders/{o['number']}/review", {"decision": "accept"}).status_code == 200
    (item,) = [x for x in po.get(f"{API}/notifications").json["items"] if x["kind"] == "alert"]
    assert item["doneLabel"] == "Accepted" and item["link"]["buttons"] == [] and item["read"] is True
    assert item["link"]["status"] == "received" and item["link"]["url"] == f"/orders/{o['number']}"


# ---- The bell ----


def test_stock_request_buttons_follow_the_rules(app, po, sani, seeded):
    opening(seeded["warehouses"]["Kaduna"].id, {products()[0].id: 50})
    loss(app, sani, products()[0].id)
    (n,) = po.get(f"{API}/notifications").json["items"]
    assert n["kind"] == "stock" and n["title"] == "Stock" and n["actor"] == "Sani Danjuma"
    assert n["link"]["buttons"] == ["approve", "reject"] and n["link"]["ref"] == "SR-0001"
    musa = sign_in(app, MUSA)
    assert post(musa, "/stock-requests/SR-0001/decide", {"approve": True}).status_code == 200
    (n,) = po.get(f"{API}/notifications").json["items"]
    assert n["doneLabel"] == "Approved" and n["link"]["buttons"] == []


def test_read_one_read_all_and_paging(app, po, seeded):
    for _ in range(3):
        place(po, seeded)
    owner = sign_in(app, OWNER)
    page = owner.get(f"{API}/notifications").json
    assert page["unreadCount"] == 3 and len(page["items"]) == 3 and page["nextCursor"] is None
    first = page["items"][0]
    r = post(owner, f"/notifications/{first['id']}/read")
    assert r.status_code == 200 and r.json["unreadCount"] == 2
    assert post(po, f"/notifications/{first['id']}/read").status_code == 404  # someone else's
    assert post(owner, "/notifications/read-all").json["unreadCount"] == 0
    assert owner.get(f"{API}/notifications").json["unreadCount"] == 0
    for _ in range(30):
        place(po, seeded)
    p1 = owner.get(f"{API}/notifications").json
    assert len(p1["items"]) == 30 and p1["nextCursor"]
    p2 = owner.get(f"{API}/notifications?cursor={p1['nextCursor']}").json
    assert len(p2["items"]) == 3 and p2["nextCursor"] is None
    assert {x["id"] for x in p1["items"]}.isdisjoint({x["id"] for x in p2["items"]})


def test_badges_count_what_waits_on_each_person(app, po, sani, seeded):
    to_review(app, po, sani, seeded)
    opening(seeded["warehouses"]["Kaduna"].id, {products()[0].id: 50})
    loss(app, sani, products()[0].id)
    b = po.get(f"{API}/me/badges").json
    assert b["orders"] >= 1 and b["stock"] == 1 and b["bell"] >= 2
    assert sani.get(f"{API}/me/badges").json["stock"] == 0  # the requester has nothing to decide
    musa = sign_in(app, MUSA)
    assert musa.get(f"{API}/me/badges").json["stock"] == 1
    owner = sign_in(app, OWNER)
    ob = owner.get(f"{API}/me/badges").json
    assert set(ob) == {"bell", "orders", "stock", "sales", "expenses", "people"}


# ---- Web Push ----


def test_only_known_push_services_are_accepted(app, po, seeded):
    for bad in (
        "http://fcm.googleapis.com/x",
        "https://localhost/push",
        "https://169.254.169.254/latest",
        "https://evil.example.com/fcm.googleapis.com",
        "https://fcm.googleapis.com.evil.com/x",
        "https://user@fcm.googleapis.com/x",
        "https://fcm.googleapis.com:8443/x",
    ):
        r = post(po, "/push/subscribe", {"endpoint": bad, "keys": KEYS})
        assert r.status_code == 400, bad
    for good in (
        FCM,
        "https://web.push.apple.com/QH4",
        "https://wns2-db5p.notify.windows.com/w/?token=x",
        "https://updates.push.services.mozilla.com/wpush/v2/x",
    ):
        assert post(po, "/push/subscribe", {"endpoint": good, "keys": KEYS}).status_code == 201


def test_endpoint_moves_to_the_new_user_and_logout_removes_it(app, po, seeded):
    post(po, "/push/subscribe", {"endpoint": FCM, "keys": KEYS})
    sani = sign_in(app, SANI)
    post(sani, "/push/subscribe", {"endpoint": FCM, "keys": KEYS})
    (sub,) = db.session.execute(select(PushSubscription)).scalars().all()
    assert sub.user_id == uid(SANI)
    assert post(sani, "/auth/logout").status_code == 200
    assert db.session.execute(select(PushSubscription)).first() is None


def test_unsubscribe_removes_only_your_own(app, po, seeded):
    post(po, "/push/subscribe", {"endpoint": FCM, "keys": KEYS})
    sani = sign_in(app, SANI)
    sani.delete(f"{API}/push/subscribe", json={"endpoint": FCM}, headers=ORIGIN)
    assert db.session.execute(select(PushSubscription)).first() is not None
    po.delete(f"{API}/push/subscribe", json={"endpoint": FCM}, headers=ORIGIN)
    assert db.session.execute(select(PushSubscription)).first() is None


def test_push_is_sent_after_the_save_with_a_link(app, po, sani, seeded, pushes):
    assert sani.get(f"{API}/push/key").json["publicKey"] == "BPublicKeyForTests"
    post(sani, "/push/subscribe", {"endpoint": FCM, "keys": KEYS})
    place(po, seeded)
    assert len(pushes) == 1
    endpoint, body = pushes[0]
    assert endpoint == FCM and body["title"] == "New order" and body["url"] == "/orders/KDB-0001"
    assert "placed KDB-0001" in body["body"]


def test_nothing_is_pushed_for_work_that_rolled_back(app, po, seeded, pushes):
    owner = sign_in(app, OWNER)
    post(owner, "/push/subscribe", {"endpoint": FCM, "keys": KEYS})
    bad = {
        "warehouseId": str(seeded["warehouses"]["Kaduna"].id),
        "newDriver": {"name": "D", "phone": "08030009999"},
        "items": [{"productId": str(products()[0].id), "qty": 1}],
        "eta": "2000-01-01T00:00:00+00:00",
    }
    assert post(po, "/orders", bad).status_code == 400
    assert pushes == []


def test_dead_subscriptions_are_removed(app, po, seeded, monkeypatch, pushes):
    from pywebpush import WebPushException

    class Gone:
        status_code = 410

    def gone(*_a):
        raise WebPushException("gone", response=Gone())

    monkeypatch.setattr(push, "webpush_call", gone)
    owner = sign_in(app, OWNER)
    post(owner, "/push/subscribe", {"endpoint": FCM, "keys": KEYS})
    place(po, seeded)
    assert db.session.execute(select(PushSubscription)).first() is None


def test_push_off_without_keys(app, po, sani, seeded, monkeypatch):
    called = []
    monkeypatch.setattr(push, "webpush_call", lambda *a: called.append(a))
    post(sani, "/push/subscribe", {"endpoint": FCM, "keys": KEYS})
    place(po, seeded)
    assert called == [] and sani.get(f"{API}/push/key").json["publicKey"] is None


# ---- Owner reports ----


def test_owner_overview_and_sales_report(app, po, sani, seeded):
    from tests.test_phase4_orders import counted_body, to_delivered

    o = to_delivered(app, po, seeded)
    assert post(sani, f"/orders/{o['number']}/count", {"items": counted_body(o, {})}).json["status"] == "received"
    place(po, seeded)
    grace = sign_in(app, GRACE)
    p = db.session.get(Product, uuid.UUID(o["items"][0]["productId"]))  # a product this order brought in
    sale = {
        "clientRef": "pos-report-0001",
        "items": [{"productId": str(p.id), "qty": 10}],
        "payMode": "full",
        "payment": {"amount": p.price_naira * 10, "method": "cash"},
    }
    assert post(grace, "/sales", sale).status_code == 201
    owner = sign_in(app, OWNER)
    ov = owner.get(f"{API}/reports/overview").json
    assert ov["packsReceivedThisWeek"] == 700
    assert ov["ordersMoving"]["assigned"] == 1 and ov["salesToday"]["sold"] == p.price_naira * 10
    kad = next(w for w in ov["stock"] if w["name"] == "Kaduna Warehouse")
    assert kad["packs"] == 690  # 700 received, 10 sold
    rep = owner.get(f"{API}/reports/sales").json
    assert rep["totals"]["sales"] == 1 and rep["products"] == [
        {"product": p.name, "packs": 10, "sold": p.price_naira * 10}
    ]
    assert po.get(f"{API}/reports/overview").status_code == 403
    assert grace.get(f"{API}/reports/sales").status_code == 403
