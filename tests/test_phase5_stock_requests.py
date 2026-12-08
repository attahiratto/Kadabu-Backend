"""Phase 5: stock requests, spot checks and the stock differences report.

The guide's "Stock" acceptance tests, plus the 7-day expiry, superseded count requests and
the confirmed 24-hour spot-check rule.
"""

import threading
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.auth.sessions import now
from app.extensions import db
from app.models import (
    File,
    Notification,
    Product,
    SpotCheck,
    StockLevel,
    StockMovement,
    StockRequest,
    User,
    UserRole,
)
from app.services.stock import Movement, move_stock
from app.storage import get_storage
from tests.conftest import ORIGIN, admin_sign_in, sign_in

API = "/api/v1"
OWNER, MUSA, ABDULLAHI = "+2348030001002", "+2348030001003", "+2348030001012"
HAUWA, SANI, FATIMA, GRACE = "+2348030001006", "+2348030001007", "+2348030001009", "+2348030001011"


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


def opening(wh, packs: dict):
    move_stock([Movement(wh, p, n, "opening") for p, n in packs.items()])
    db.session.commit()


def photo(app, c, kind):
    r = post(c, "/uploads", {"kind": kind, "mime": "image/jpeg", "bytes": 90_000})
    assert r.status_code == 201, r.json
    with app.app_context():
        f = db.session.get(File, r.json["fileId"])
        get_storage().put(f.storage_key, 90_000, "image/jpeg")
    return r.json["fileId"]


def grant(phone, role):
    db.session.add(UserRole(user_id=uid(phone), role=role))
    db.session.commit()


@pytest.fixture
def kad(seeded):
    """Kaduna with 50 packs of every product."""
    wh = seeded["warehouses"]["Kaduna"].id
    opening(wh, {p.id: 50 for p in products()})
    return wh


@pytest.fixture
def sani(app, seeded):
    return sign_in(app, SANI)


@pytest.fixture
def po(app, seeded):
    return sign_in(app, ABDULLAHI)


def loss(app, sani, product, packs=5, with_photo=True):
    body = {"kind": "loss", "productId": str(product), "packs": packs, "reason": "Damaged in store"}
    if with_photo:
        body["fileId"] = photo(app, sani, "damage")
    return post(sani, "/stock-requests", body)


def all_counted(c=None):
    return [{"productId": str(p.id), "counted": (c or {}).get(p.id, 50)} for p in products()]


# ---- Loss requests ----


def test_loss_needs_a_photo_and_changes_nothing_until_decided(app, sani, kad):
    p = products()[0].id
    r = loss(app, sani, p, with_photo=False)
    assert r.status_code == 400 and r.json["error"]["code"] == "VALIDATION"
    r = loss(app, sani, p)
    assert r.status_code == 201, r.json
    assert r.json["number"] == "SR-0001" and r.json["status"] == "pending" and r.json["lines"][0]["delta"] == -5
    assert r.json["lines"][0]["systemPacks"] == 50
    assert level(kad, p) == 50
    told = {n.user_id for n in db.session.execute(select(Notification).where(Notification.kind == "stock")).scalars()}
    assert told == {uid(ABDULLAHI), uid(MUSA)}  # every active PO, not the requester


def test_loss_bigger_than_stock_is_refused(app, sani, kad):
    r = loss(app, sani, products()[0].id, packs=51)
    assert r.status_code == 400 and r.json["error"]["details"]["available"] == 50


def test_requester_who_is_also_po_cannot_approve_own_request(app, kad):
    grant(SANI, "po")
    c = sign_in(app, SANI, role="manager")
    sr = loss(app, c, products()[0].id).json
    r = c.post(f"{API}/auth/role", json={"role": "po"}, headers=ORIGIN)
    assert r.status_code == 200
    r = post(c, f"/stock-requests/{sr['number']}/decide", {"approve": True})
    assert r.status_code == 403 and r.json["error"]["code"] == "NOT_YOUR_DECISION"
    assert level(kad, products()[0].id) == 50


def test_another_po_approves_stock_goes_down_with_ledger_row(app, sani, po, kad):
    p = products()[0].id
    sr = loss(app, sani, p).json
    assert po.get(f"{API}/stock-requests/{sr['id']}").json["can"]["decide"] is True
    r = post(po, f"/stock-requests/{sr['number']}/decide", {"approve": True, "note": "Seen the photo"})
    assert r.status_code == 200 and r.json["status"] == "approved"
    assert level(kad, p) == 45
    m = db.session.execute(select(StockMovement).where(StockMovement.kind == "loss")).scalar_one()
    assert (m.delta, m.requested_by, m.approved_by) == (-5, uid(SANI), uid(ABDULLAHI))
    musa_task = db.session.execute(
        select(Notification).where(Notification.user_id == uid(MUSA), Notification.kind == "stock")
    ).scalar_one()
    assert musa_task.done_label == "Approved"
    told = db.session.execute(
        select(Notification).where(
            Notification.user_id == uid(SANI), Notification.kind == "stock", Notification.user_id == uid(SANI)
        )
    ).scalar_one()
    assert "approved" in told.text
    assert post(po, f"/stock-requests/{sr['number']}/decide", {"approve": False}).json["error"]["code"] == "STALE_STATE"


def test_reject_changes_nothing(app, sani, po, kad):
    sr = loss(app, sani, products()[0].id).json
    r = post(po, f"/stock-requests/{sr['id']}/decide", {"approve": False})
    assert r.status_code == 200 and r.json["status"] == "rejected"
    assert level(kad, products()[0].id) == 50
    assert db.session.execute(select(StockMovement).where(StockMovement.kind == "loss")).first() is None


def test_approval_that_would_go_below_zero_is_refused(app, sani, po, kad):
    p = products()[0].id
    first, second = loss(app, sani, p, packs=40).json, loss(app, sani, p, packs=40).json
    assert post(po, f"/stock-requests/{first['id']}/decide", {"approve": True}).status_code == 200
    r = post(po, f"/stock-requests/{second['id']}/decide", {"approve": True})
    assert r.status_code == 409 and r.json["error"]["code"] == "INSUFFICIENT_STOCK"
    assert r.json["error"]["details"]["available"] == 10
    assert level(kad, p) == 10
    assert db.session.get(StockRequest, second["id"]).status == "pending"


def test_two_pos_approving_at_once_moves_stock_once(app, sani, kad):
    p = products()[0].id
    sr = loss(app, sani, p).json
    clients = [sign_in(app, ABDULLAHI), sign_in(app, MUSA)]
    barrier, codes = threading.Barrier(2), []

    def go(c):
        barrier.wait()
        codes.append(post(c, f"/stock-requests/{sr['id']}/decide", {"approve": True}).status_code)

    ts = [threading.Thread(target=go, args=(c,)) for c in clients]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [200, 409]
    assert level(kad, p) == 45


def test_owner_and_admin_cannot_decide_or_spot_check(app, sani, kad, seeded):
    sr = loss(app, sani, products()[0].id).json
    owner, admin = sign_in(app, OWNER), admin_sign_in(app, MUSA)
    for c in (owner, admin, sani):
        r = post(c, f"/stock-requests/{sr['id']}/decide", {"approve": True})
        assert r.status_code == 403 and r.json["error"]["code"] == "FORBIDDEN"
        r = post(c, "/spot-checks", {"warehouseId": str(kad), "items": all_counted()})
        assert r.status_code == 403
    assert admin.get(f"{API}/stock-requests").status_code == 403


# ---- Count requests ----


def test_count_request_keeps_only_differences_and_needs_a_note(app, sani, po, kad):
    ps = products()
    body = {
        "kind": "count",
        "reason": "Found extra stock",
        "items": [{"productId": str(ps[0].id), "counted": 53}, {"productId": str(ps[1].id), "counted": 50}],
    }
    assert post(sani, "/stock-requests", body).status_code == 400  # note missing
    r = post(sani, "/stock-requests", {**body, "note": "Behind the pallets"})
    assert r.status_code == 201 and [x["delta"] for x in r.json["lines"]] == [3]
    same = {**body, "note": "x", "items": [{"productId": str(ps[1].id), "counted": 50}]}
    r2 = post(sani, "/stock-requests", same)
    assert r2.status_code == 409 and r2.json["error"]["code"] == "NOTHING_CHANGED"
    assert post(po, f"/stock-requests/{r.json['id']}/decide", {"approve": True}).status_code == 200
    assert level(kad, ps[0].id) == 53
    m = db.session.execute(select(StockMovement).where(StockMovement.kind == "count_fix")).scalar_one()
    assert m.delta == 3 and m.requested_by == uid(SANI)


def test_old_pending_request_expires_after_seven_days(app, sani, po, kad):
    sr = loss(app, sani, products()[0].id).json
    db.session.execute(update(StockRequest).values(created_at=now() - timedelta(days=8)))
    db.session.commit()
    r = post(po, f"/stock-requests/{sr['id']}/decide", {"approve": True})
    assert r.status_code == 409 and r.json["error"]["code"] == "STALE_STATE"
    assert po.get(f"{API}/stock-requests/{sr['id']}").json["status"] == "cancelled"
    assert level(kad, products()[0].id) == 50


def test_applied_spot_check_cancels_pending_count_request(app, sani, po, kad):
    p = products()[0].id
    body = {
        "kind": "count",
        "reason": "Stock missing",
        "note": "Short",
        "items": [{"productId": str(p), "counted": 47}],
    }
    sr = post(sani, "/stock-requests", body).json
    chk = post(po, "/spot-checks", {"warehouseId": str(kad), "items": all_counted({p: 47})}).json
    assert post(po, f"/spot-checks/{chk['id']}/apply").status_code == 200
    assert level(kad, p) == 47
    assert po.get(f"{API}/stock-requests/{sr['id']}").json["status"] == "cancelled"
    r = post(sign_in(app, MUSA), f"/stock-requests/{sr['id']}/decide", {"approve": True})
    assert r.status_code == 409  # can't take the 3 packs off a second time
    assert level(kad, p) == 47


# ---- Spot checks ----


def test_spot_check_applies_difference_found_at_check_time(app, sani, po, kad):
    ps = products()
    chk = post(po, "/spot-checks", {"warehouseId": str(kad), "items": all_counted({ps[0].id: 46, ps[1].id: 52})})
    assert chk.status_code == 201 and chk.json["differences"] == 2 and chk.json["can"]["apply"] is True
    assert level(kad, ps[0].id) == 50  # nothing changes yet
    # Stock moves between the check and applying it (here an approved loss of 10).
    sr = loss(app, sani, ps[0].id, packs=10).json
    assert post(sign_in(app, MUSA), f"/stock-requests/{sr['id']}/decide", {"approve": True}).status_code == 200
    r = post(po, f"/spot-checks/{chk.json['id']}/apply")
    assert r.status_code == 200 and r.json["appliedAt"]
    assert level(kad, ps[0].id) == 36  # 50 - 10 - 4, not reset to 46
    assert level(kad, ps[1].id) == 52
    rows = db.session.execute(select(StockMovement.delta).where(StockMovement.kind == "spot_check")).scalars().all()
    assert sorted(rows) == [-4, 2]
    assert post(po, f"/spot-checks/{chk.json['id']}/apply").json["error"]["code"] == "STALE_STATE"
    assert level(kad, ps[0].id) == 36
    told = (
        db.session.execute(
            select(Notification).where(Notification.kind == "stock", Notification.text.contains("spot check"))
        )
        .scalars()
        .all()
    )
    assert {n.user_id for n in told} == {uid(SANI), uid(FATIMA)}  # Kaduna's Managers, not the PO
    assert "-4" in told[0].text


def test_spot_check_older_than_24_hours_is_refused(app, po, kad):
    chk = post(po, "/spot-checks", {"warehouseId": str(kad), "items": all_counted({products()[0].id: 40})}).json
    db.session.execute(update(SpotCheck).values(created_at=now() - timedelta(hours=25)))
    db.session.commit()
    r = post(po, f"/spot-checks/{chk['id']}/apply")
    assert r.status_code == 409 and "24 hours" in r.json["error"]["message"]
    assert level(kad, products()[0].id) == 50


def test_po_who_manages_the_warehouse_cannot_spot_check_it(app, kad, seeded):
    grant(SANI, "po")
    c = sign_in(app, SANI, role="po")
    r = post(c, "/spot-checks", {"warehouseId": str(kad), "items": all_counted()})
    assert r.status_code == 403 and r.json["error"]["code"] == "NOT_YOUR_DECISION"
    mai = seeded["warehouses"]["Maiduguri"].id
    zero = [{"productId": str(p.id), "counted": 0} for p in products()]
    assert post(c, "/spot-checks", {"warehouseId": str(mai), "items": zero}).status_code == 201


def test_spot_check_must_count_every_product_including_archived_with_stock(app, po, kad):
    ps = products()
    db.session.execute(update(Product).where(Product.id == ps[0].id).values(archived_at=now()))
    db.session.commit()
    partial = [x for x in all_counted() if x["productId"] != str(ps[0].id)]
    r = post(po, "/spot-checks", {"warehouseId": str(kad), "items": partial})
    assert r.status_code == 400 and r.json["error"]["details"]["missing"] == [str(ps[0].id)]
    assert post(po, "/spot-checks", {"warehouseId": str(kad), "items": all_counted()}).status_code == 201


def test_owner_can_read_spot_checks(app, po, kad):
    post(po, "/spot-checks", {"warehouseId": str(kad), "items": all_counted()})
    r = sign_in(app, OWNER).get(f"{API}/spot-checks")
    assert r.status_code == 200 and len(r.json["items"]) == 1 and r.json["items"][0]["can"]["apply"] is False


# ---- Reading and access ----


def test_managers_see_only_their_warehouse_requests(app, sani, po, kad):
    sr = loss(app, sani, products()[0].id).json
    hauwa = sign_in(app, HAUWA)
    assert hauwa.get(f"{API}/stock-requests").json["items"] == []
    assert hauwa.get(f"{API}/stock-requests/{sr['id']}").status_code == 404
    assert [x["number"] for x in sani.get(f"{API}/stock-requests").json["items"]] == ["SR-0001"]
    assert len(po.get(f"{API}/stock-requests?status=pending").json["items"]) == 1
    assert sign_in(app, GRACE).get(f"{API}/stock-requests").status_code == 403


def test_request_list_pages(app, sani, po, kad):
    for _ in range(3):
        loss(app, sani, products()[0].id, packs=1)
    page = po.get(f"{API}/stock-requests?limit=2").json
    assert [x["number"] for x in page["items"]] == ["SR-0003", "SR-0002"]
    rest = po.get(f"{API}/stock-requests?limit=2&cursor={page['nextCursor']}").json
    assert [x["number"] for x in rest["items"]] == ["SR-0001"] and rest["nextCursor"] is None


def test_damage_photo_visible_only_to_those_who_see_the_request(app, sani, po, kad):
    sr = loss(app, sani, products()[0].id).json
    fid = sr["photo"]["id"]
    assert po.get(f"{API}/files/{fid}").status_code == 200
    assert sign_in(app, HAUWA).get(f"{API}/files/{fid}").status_code == 404  # other warehouse
    assert sign_in(app, GRACE).get(f"{API}/files/{fid}").status_code == 404  # POS


def test_stock_differences_report(app, sani, po, kad, seeded):
    ps = products()
    sr = loss(app, sani, ps[0].id, packs=7).json
    post(po, f"/stock-requests/{sr['id']}/decide", {"approve": True})
    chk = post(po, "/spot-checks", {"warehouseId": str(kad), "items": all_counted({ps[0].id: 43, ps[1].id: 48})}).json
    post(po, f"/spot-checks/{chk['id']}/apply")
    r = sign_in(app, OWNER).get(f"{API}/reports/stock-differences?days=30")
    assert r.status_code == 200
    (w,) = r.json["warehouses"]
    assert (w["name"], w["packsLost"], w["netCountFix"]) == ("Kaduna Warehouse", 7, -2)
    people = {x["person"]["name"]: (x["packsLost"], x["netCountFix"]) for x in w["byPerson"]}
    assert people == {"Sani Danjuma": (7, 0), "Abdullahi Garba": (0, -2)}
    assert po.get(f"{API}/reports/stock-differences").status_code == 200
    assert sani.get(f"{API}/reports/stock-differences").status_code == 403
    assert po.get(f"{API}/reports/stock-differences?days=0").status_code == 400
