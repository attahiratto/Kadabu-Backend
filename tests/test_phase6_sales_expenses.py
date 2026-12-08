"""Phase 6: point of sale, sale voiding and expense claims.

The guide's "Sales" and "Expenses" acceptance tests, plus voiding (confirmed), the Owner PIN
for claims (confirmed), and the spot-check test with a real sale in between (from phase 5).
"""

import threading
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.auth.sessions import now
from app.extensions import db
from app.models import (
    Customer,
    ExpenseType,
    File,
    Notification,
    OrderEvent,
    Product,
    Sale,
    Session,
    StockLevel,
    StockMovement,
    User,
    UserRole,
)
from app.services.stock import Movement, ledger_differences, move_stock
from app.storage import get_storage
from tests.conftest import ORIGIN, admin_sign_in, sign_in

API = "/api/v1"
OWNER, MUSA, ABDULLAHI = "+2348030001002", "+2348030001003", "+2348030001012"
HAUWA, SANI, AISHA, GRACE = "+2348030001006", "+2348030001007", "+2348030001010", "+2348030001011"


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


def grant(phone, role):
    db.session.add(UserRole(user_id=uid(phone), role=role))
    db.session.commit()


@pytest.fixture
def kad(seeded):
    wh = seeded["warehouses"]["Kaduna"].id
    opening(wh, {p.id: 100 for p in products()})
    return wh


@pytest.fixture
def mai(seeded):
    wh = seeded["warehouses"]["Maiduguri"].id
    opening(wh, {p.id: 100 for p in products()})
    return wh


@pytest.fixture
def grace(app, seeded):
    return sign_in(app, GRACE)


@pytest.fixture
def po(app, seeded):
    return sign_in(app, ABDULLAHI)


_ref = iter(range(1, 10_000))


def ref():
    return f"pos-test-{next(_ref):05d}"


def sale_body(qty=10, mode="full", amount=None, product=0, **extra):
    p = products()[product]
    total = p.price_naira * qty
    body = {"clientRef": ref(), "items": [{"productId": str(p.id), "qty": qty}], "payMode": mode, **extra}
    if mode != "later":
        body["payment"] = {"amount": total if amount is None else amount, "method": "transfer"}
    return body


def bala():
    return {"name": "Bala Stores", "phone": "0803 555 0001"}


# ---- Making a sale ----


def test_full_sale_takes_stock_and_tells_the_owner(grace, kad):
    p = products()[0]
    r = post(grace, "/sales", sale_body(qty=20, newCustomer=bala()))
    assert r.status_code == 201, r.json
    s = r.json
    assert s["number"] == "S-1001" and s["total"] == p.price_naira * 20 and s["balance"] == 0
    assert s["business"] == "Kadabu" and s["servedBy"] == "Grace Audu" and s["customer"]["name"] == "Bala Stores"
    assert s["lines"][0] == {
        "productId": str(p.id),
        "product": p.name,
        "qty": 20,
        "price": p.price_naira,
        "lineTotal": p.price_naira * 20,
    }
    assert level(kad, p.id) == 80
    m = db.session.execute(select(StockMovement).where(StockMovement.kind == "sale")).scalar_one()
    assert m.delta == -20 and str(m.sale_id) == s["id"]
    n = db.session.execute(select(Notification).where(Notification.kind == "sold")).scalar_one()
    assert n.user_id == uid(OWNER) and "sold 20 packs to Bala Stores" in n.text and "paid" in n.text


def test_sale_over_stock_changes_nothing(grace, kad):
    r = post(grace, "/sales", sale_body(qty=101, newCustomer=bala()))
    assert r.status_code == 409 and r.json["error"]["code"] == "INSUFFICIENT_STOCK"
    assert r.json["error"]["details"]["available"] == 100
    assert db.session.query(Sale).count() == 0 and db.session.query(Customer).count() == 0
    assert level(kad, products()[0].id) == 100


def test_total_is_computed_by_the_server(grace, kad):
    body = sale_body(qty=2)
    body["total"] = 1
    r = post(grace, "/sales", body)
    assert r.status_code == 201 and r.json["total"] == products()[0].price_naira * 2
    cheap = sale_body(qty=2, amount=1)
    assert post(grace, "/sales", cheap).status_code == 400  # full payment must equal the real total


def test_payment_rules(grace, kad):
    total = products()[0].price_naira * 10
    c = {"newCustomer": bala()}
    assert post(grace, "/sales", sale_body(mode="deposit", amount=total, **c)).status_code == 400
    assert post(grace, "/sales", sale_body(mode="deposit", amount=0, **c)).status_code == 400
    assert post(grace, "/sales", sale_body(mode="later")).status_code == 400  # needs a customer
    assert post(grace, "/sales", sale_body(mode="deposit", amount=1000)).status_code == 400  # walk-in pays in full
    assert (
        post(grace, "/sales", {**sale_body(mode="later", **c), "payment": {"amount": 5, "method": "cash"}}).status_code
        == 400
    )
    assert (
        post(grace, "/sales", {**sale_body(), "items": [{"productId": str(products()[0].id), "qty": 1.0}]}).status_code
        == 400
    )
    r = post(grace, "/sales", sale_body(mode="later", **c))
    assert r.status_code == 201 and r.json["paid"] == 0 and r.json["balance"] == total


def test_same_client_ref_returns_the_first_sale(app, grace, kad):
    body = sale_body(qty=5)
    first = post(grace, "/sales", body)
    again = post(grace, "/sales", body)
    assert first.status_code == 201 and again.status_code == 200 and again.json["id"] == first.json["id"]
    assert db.session.query(Sale).count() == 1 and level(kad, products()[0].id) == 95
    changed = {**body, "items": [{"productId": str(products()[0].id), "qty": 6}]}
    r = post(grace, "/sales", changed)
    assert r.status_code == 409 and r.json["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert "S-1001" not in str(r.json)
    grant(SANI, "pos")
    other = sign_in(app, SANI, role="pos")
    r = post(other, "/sales", body)
    assert r.status_code == 409 and r.json["error"]["code"] == "IDEMPOTENCY_CONFLICT" and "S-1001" not in str(r.json)
    assert db.session.query(Sale).count() == 1


def test_same_client_ref_twice_at_once_makes_one_sale(app, kad):
    clients = [sign_in(app, GRACE), sign_in(app, GRACE)]
    body = sale_body(qty=3)
    barrier, results = threading.Barrier(2), []

    def go(c):
        barrier.wait()
        r = post(c, "/sales", body)
        results.append((r.status_code, r.json.get("id")))

    ts = [threading.Thread(target=go, args=(c,)) for c in clients]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(code for code, _ in results) == [200, 201] and len({i for _, i in results}) == 1
    assert level(kad, products()[0].id) == 97


def test_two_sales_for_the_last_packs_only_one_succeeds(app, seeded):
    wh = seeded["warehouses"]["Kaduna"].id
    p = products()[0]
    opening(wh, {p.id: 5})
    clients = [sign_in(app, GRACE), sign_in(app, GRACE)]
    bodies = [sale_body(qty=5), sale_body(qty=5)]
    barrier, codes = threading.Barrier(2), []

    def go(c, b):
        barrier.wait()
        codes.append(post(c, "/sales", b).status_code)

    ts = [threading.Thread(target=go, args=x) for x in zip(clients, bodies, strict=True)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) == [201, 409]
    assert level(wh, p.id) == 0 and db.session.query(Sale).count() == 1
    assert ledger_differences() == []


def test_customer_from_another_warehouse_cannot_be_used(app, grace, kad, mai):
    aisha = sign_in(app, AISHA)
    cust = post(aisha, "/customers", bala()).json
    r = post(grace, "/sales", sale_body(customerId=cust["id"]))
    assert r.status_code == 400
    mine = post(grace, "/customers", bala()).json  # same phone, but a Kaduna customer
    assert mine["id"] != cust["id"]
    again = post(grace, "/sales", sale_body(newCustomer={"name": "Bala", "phone": "08035550001"})).json
    assert again["customer"]["id"] == mine["id"]  # reused by phone at this warehouse


def test_pos_at_kaduna_cannot_sell_from_or_see_maiduguri(app, grace, kad, mai):
    s = post(sign_in(app, AISHA), "/sales", sale_body(qty=1)).json
    assert grace.get(f"{API}/sales/{s['number']}").status_code == 404
    assert grace.get(f"{API}/sales/{s['id']}/receipt").status_code == 404
    assert grace.get(f"{API}/sales").json["items"] == []
    assert grace.get(f"{API}/sales?warehouse_id={mai}").status_code == 404
    post(grace, "/sales", sale_body(qty=1))
    assert level(mai, products()[0].id) == 99 and level(kad, products()[0].id) == 99
    owner = sign_in(app, OWNER)
    assert len(owner.get(f"{API}/sales").json["items"]) == 2
    assert post(owner, "/sales", sale_body()).status_code == 403
    assert post(sign_in(app, ABDULLAHI), "/sales", sale_body()).status_code == 403


# ---- Balance payments and money owed ----


def deposit_sale(grace, amount=10_000):
    r = post(grace, "/sales", sale_body(qty=10, mode="deposit", amount=amount, newCustomer=bala()))
    assert r.status_code == 201, r.json
    return r.json


def test_balance_payment_rules(grace, kad):
    s = deposit_sale(grace)
    balance = s["balance"]
    r = post(grace, f"/sales/{s['number']}/payments", {"clientRef": ref(), "amount": balance + 1, "method": "cash"})
    assert r.status_code == 400 and r.json["error"]["details"]["balance"] == balance
    r = post(grace, f"/sales/{s['id']}/payments", {"clientRef": ref(), "amount": balance, "method": "cash"})
    assert r.status_code == 201 and r.json["balance"] == 0 and len(r.json["payments"]) == 2
    r = post(grace, f"/sales/{s['id']}/payments", {"clientRef": ref(), "amount": 1, "method": "cash"})
    assert r.status_code == 409


def test_two_balance_payments_at_once_only_one_succeeds(app, grace, kad):
    s = deposit_sale(grace)
    clients = [sign_in(app, GRACE), sign_in(app, GRACE)]
    bodies = [{"clientRef": ref(), "amount": s["balance"], "method": "cash"} for _ in clients]
    barrier, codes = threading.Barrier(2), []

    def go(c, b):
        barrier.wait()
        codes.append(post(c, f"/sales/{s['id']}/payments", b).status_code)

    ts = [threading.Thread(target=go, args=x) for x in zip(clients, bodies, strict=True)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(codes) in ([201, 400], [201, 409])
    db.session.expire_all()
    sale = db.session.get(Sale, s["id"])
    assert sale.paid_naira == sale.total_naira


def test_repeated_payment_is_recorded_once(grace, kad):
    s = deposit_sale(grace)
    body = {"clientRef": ref(), "amount": 1_000, "method": "cash"}
    assert post(grace, f"/sales/{s['id']}/payments", body).status_code == 201
    again = post(grace, f"/sales/{s['id']}/payments", body)
    assert again.status_code == 200 and again.json["paid"] == 11_000


def test_owed_list_oldest_first_and_customer_total(app, grace, kad):
    first, second = deposit_sale(grace, 10_000), deposit_sale(grace, 20_000)
    r = grace.get(f"{API}/sales/owed").json
    assert [x["number"] for x in r["items"]] == [first["number"], second["number"]]
    assert r["items"][0]["customerPhone"] == "+2348035550001"
    assert r["totalOwed"] == first["balance"] + second["balance"]
    (c,) = grace.get(f"{API}/customers?q=bala").json["items"]
    assert c["owed"] == r["totalOwed"]
    assert sign_in(app, OWNER).get(f"{API}/sales/owed").json["totalOwed"] == r["totalOwed"]
    assert sign_in(app, SANI).get(f"{API}/sales/owed").status_code == 403


def test_sales_today_report(app, grace, kad):
    deposit_sale(grace, 10_000)
    post(grace, "/sales", sale_body(qty=1))
    r = sign_in(app, OWNER).get(f"{API}/reports/sales-today")
    assert r.status_code == 200
    k = next(w for w in r.json["warehouses"] if w["warehouse"] == "Kaduna Warehouse")
    price = products()[0].price_naira
    assert (k["sales"], k["sold"], k["collected"]) == (2, price * 11, 10_000 + price)
    assert k["owedOnTodaysSales"] == price * 10 - 10_000
    assert grace.get(f"{API}/reports/sales-today").status_code == 403


# ---- Voiding ----


def test_void_asked_by_pos_approved_by_po_puts_stock_back(app, grace, po, kad):
    s = deposit_sale(grace)
    r = post(grace, f"/sales/{s['id']}/void-request", {"reason": "Wrong product keyed in"})
    assert r.status_code == 200 and r.json["voidRequest"]["reason"] == "Wrong product keyed in"
    assert post(grace, f"/sales/{s['id']}/void-request", {"reason": "again"}).status_code == 409
    pending = po.get(f"{API}/sales/void-requests").json["items"]
    assert [x["number"] for x in pending] == [s["number"]] and pending[0]["can"]["decideVoid"] is True
    r = post(po, f"/sales/{s['number']}/void", {"approve": True, "note": "Refunded ₦10,000 cash"})
    assert r.status_code == 200 and r.json["voided"]["note"] == "Refunded ₦10,000 cash" and r.json["balance"] == 0
    assert level(kad, products()[0].id) == 100
    back = db.session.execute(select(StockMovement).where(StockMovement.kind == "sale_void")).scalar_one()
    assert (back.delta, back.requested_by, back.approved_by) == (10, uid(GRACE), uid(ABDULLAHI))
    told = (
        db.session.execute(
            select(Notification).where(Notification.kind == "void", Notification.text.contains("voided"))
        )
        .scalars()
        .all()
    )
    assert {n.user_id for n in told} == {uid(OWNER), uid(GRACE)} and "Refund ₦10,000" in told[0].text
    musa = db.session.execute(
        select(Notification).where(Notification.user_id == uid(MUSA), Notification.kind == "void")
    ).scalar_one()
    assert musa.done_label == "Approved"
    pay = post(grace, f"/sales/{s['id']}/payments", {"clientRef": ref(), "amount": 1, "method": "cash"})
    assert pay.status_code == 409
    assert post(po, f"/sales/{s['id']}/void", {"approve": True}).status_code == 409  # once only
    assert grace.get(f"{API}/sales/owed").json["items"] == []


def test_void_rejected_leaves_the_sale(grace, po, kad):
    s = deposit_sale(grace)
    post(grace, f"/sales/{s['id']}/void-request", {"reason": "Oops"})
    r = post(po, f"/sales/{s['id']}/void", {"approve": False, "note": "Sale was right"})
    assert r.status_code == 200 and r.json["voided"] is None and r.json["voidRequest"] is None
    assert level(kad, products()[0].id) == 90
    assert post(grace, f"/sales/{s['id']}/void-request", {"reason": "Really wrong"}).status_code == 200


def test_pos_who_is_also_po_cannot_approve_own_void(app, kad):
    grant(GRACE, "po")
    c = sign_in(app, GRACE, role="pos")
    s = post(c, "/sales", sale_body(qty=1)).json
    post(c, f"/sales/{s['id']}/void-request", {"reason": "Mistake"})
    assert c.post(f"{API}/auth/role", json={"role": "po"}, headers=ORIGIN).status_code == 200
    r = post(c, f"/sales/{s['id']}/void", {"approve": True})
    assert r.status_code == 403 and r.json["error"]["code"] == "NOT_YOUR_DECISION"


def test_only_pos_asks_and_only_po_decides_voids(app, grace, kad):
    s = post(grace, "/sales", sale_body(qty=1)).json
    owner = sign_in(app, OWNER)
    assert post(owner, f"/sales/{s['id']}/void-request", {"reason": "x"}).status_code == 403
    post(grace, f"/sales/{s['id']}/void-request", {"reason": "x"})
    for c in (owner, grace, admin_sign_in(app, MUSA)):
        assert post(c, f"/sales/{s['id']}/void", {"approve": True}).status_code == 403


def test_spot_check_keeps_a_sale_made_before_it_is_applied(app, grace, po, kad):
    p = products()[0]
    counted = [{"productId": str(x.id), "counted": 96 if x.id == p.id else 100} for x in products()]
    chk = post(po, "/spot-checks", {"warehouseId": str(kad), "items": counted}).json
    assert post(grace, "/sales", sale_body(qty=10)).status_code == 201  # sold after the count
    assert post(po, f"/spot-checks/{chk['id']}/apply").status_code == 200
    assert level(kad, p.id) == 86  # 100 - 10 sold - 4 found missing; the sale is not erased


# ---- Expense claims ----


def fuel():
    return db.session.execute(select(ExpenseType).where(ExpenseType.name == "Fuel")).scalar_one()


def receipt(app, c):
    r = post(c, "/uploads", {"kind": "receipt", "mime": "image/jpeg", "bytes": 50_000})
    with app.app_context():
        f = db.session.get(File, r.json["fileId"])
        get_storage().put(f.storage_key, 50_000, "image/jpeg")
    return r.json["fileId"]


def owner_with_pin(app, phone=OWNER, pin="2468"):
    c = sign_in(app, phone, role="owner")
    r = post(c, "/auth/owner/pin", {"pin": pin, "pinRepeat": pin})
    assert r.status_code == 200, r.json
    return c


def claim(c, amount=15_000, **extra):
    r = post(c, "/expenses", {"typeId": str(fuel().id), "amount": amount, **extra})
    assert r.status_code == 201, r.json
    return r.json


def test_only_pos_can_claim(app, seeded):
    body = {"typeId": str(fuel().id), "amount": 1000}
    for c in (sign_in(app, SANI), sign_in(app, GRACE), sign_in(app, OWNER), admin_sign_in(app, MUSA)):
        assert post(c, "/expenses", body).status_code == 403
        assert c.get(f"{API}/expenses").status_code in (200, 403)
    assert sign_in(app, SANI).get(f"{API}/expenses").status_code == 403
    assert sign_in(app, GRACE).get(f"{API}/expenses").status_code == 403


def test_claim_notifies_owners_and_shows_on_its_order(app, po, seeded):
    order = post(
        po,
        "/orders",
        {
            "warehouseId": str(seeded["warehouses"]["Kaduna"].id),
            "newDriver": {"name": "Yusuf Bello", "phone": "0803 000 1005"},
            "items": [{"productId": str(products()[0].id), "qty": 10}],
        },
    ).json
    c = claim(po, orderId=order["id"], note="Diesel to Kaduna", fileId=receipt(app, po))
    assert c["status"] == "pending" and c["order"]["number"] == order["number"]
    n = db.session.execute(select(Notification).where(Notification.kind == "expense")).scalar_one()
    assert n.user_id == uid(OWNER) and "₦15,000" in n.text and order["number"] in n.text
    ev = db.session.execute(select(OrderEvent).where(OrderEvent.type == "expense")).scalar_one()
    assert "₦15,000" in ev.text
    detail = po.get(f"{API}/orders/{order['number']}").json
    assert any(f["kind"] == "receipt" for f in detail["files"])
    assert sign_in(app, SANI).get(f"{API}/files/{c['receipt']['id']}").status_code == 200  # sees the order
    assert sign_in(app, MUSA).get(f"{API}/files/{c['receipt']['id']}").status_code == 200  # PO sees orders


def test_owner_approves_with_pin_then_pays(app, po, seeded):
    c = claim(po)
    owner = owner_with_pin(app)
    r = post(owner, f"/expenses/{c['id']}/pay", {"pin": "2468"})
    assert r.status_code == 409  # pay before approve
    r = post(owner, f"/expenses/{c['id']}/approve", {})
    assert r.status_code == 403 and r.json["error"]["code"] == "PIN_REQUIRED"
    r = post(owner, f"/expenses/{c['id']}/approve", {"pin": "1111"})
    assert r.status_code == 401 and r.json["error"]["code"] == "PIN_WRONG"
    r = post(owner, f"/expenses/{c['id']}/approve", {"pin": "2468", "note": "OK"})
    assert r.status_code == 200 and r.json["status"] == "approved" and r.json["can"]["pay"] is True
    r = post(owner, f"/expenses/{c['id']}/pay", {"pin": "2468"})
    assert r.status_code == 200 and r.json["status"] == "reimbursed" and r.json["paidBy"]["name"] == "Alhaji Umar Bello"
    told = (
        db.session.execute(
            select(Notification).where(Notification.kind == "expense", Notification.user_id == uid(ABDULLAHI))
        )
        .scalars()
        .all()
    )
    assert len(told) == 2 and all(n.user_id == uid(ABDULLAHI) for n in told)
    task = db.session.execute(
        select(Notification).where(Notification.kind == "expense", Notification.user_id == uid(OWNER))
    ).scalar_one()
    assert task.done_label == "Approved"  # the Owner's task ended at approval


def test_reject_needs_no_pin(app, po, seeded):
    c = claim(po)
    r = post(sign_in(app, OWNER), f"/expenses/{c['id']}/reject", {"note": "No receipt"})
    assert r.status_code == 200 and r.json["status"] == "rejected"


def test_owner_who_is_also_po_cannot_approve_own_claim(app, seeded):
    grant(ABDULLAHI, "owner")
    c = sign_in(app, ABDULLAHI, role="po")
    cl = claim(c)
    assert c.post(f"{API}/auth/role", json={"role": "owner"}, headers=ORIGIN).status_code == 200
    assert post(c, "/auth/owner/pin", {"pin": "1357", "pinRepeat": "1357"}).status_code == 200
    r = post(c, f"/expenses/{cl['id']}/approve", {"pin": "1357"})
    assert r.status_code == 403 and r.json["error"]["code"] == "NOT_YOUR_DECISION"
    assert post(owner_with_pin(app), f"/expenses/{cl['id']}/approve", {"pin": "2468"}).status_code == 200


def test_owner_pin_only_from_a_fresh_sign_in_and_only_once(app, seeded):
    c = sign_in(app, OWNER)
    db.session.execute(update(Session).values(created_at=now() - timedelta(hours=1)))
    db.session.commit()
    r = post(c, "/auth/owner/pin", {"pin": "2468", "pinRepeat": "2468"})
    assert r.status_code == 403 and r.json["error"]["code"] == "PIN_REQUIRED"
    c = owner_with_pin(app)
    assert post(c, "/auth/owner/pin", {"pin": "9999", "pinRepeat": "9999"}).status_code == 403
    assert post(sign_in(app, ABDULLAHI), "/auth/owner/pin", {"pin": "1234", "pinRepeat": "1234"}).status_code == 403


def test_po_sees_only_own_claims(app, po, seeded):
    claim(po)
    musa = sign_in(app, MUSA)
    mine = claim(musa, amount=2_000)
    assert [x["amount"] for x in musa.get(f"{API}/expenses").json["items"]] == [2_000]
    assert po.get(f"{API}/expenses/{mine['id']}").status_code == 404
    assert len(sign_in(app, OWNER).get(f"{API}/expenses?status=pending").json["items"]) == 2


def test_expenses_report(app, po, seeded):
    a, b = claim(po, amount=10_000), claim(po, amount=5_000)
    claim(po, amount=99)
    owner = owner_with_pin(app)
    post(owner, f"/expenses/{a['id']}/approve", {"pin": "2468"})
    post(owner, f"/expenses/{b['id']}/approve", {"pin": "2468"})
    post(owner, f"/expenses/{b['id']}/pay", {"pin": "2468"})
    r = owner.get(f"{API}/reports/expenses").json
    assert r["byType"] == [{"type": "Fuel", "total": 15_000, "claims": 2}]
    assert (r["total"], r["pending"], r["approvedNotPaid"]) == (15_000, 99, 10_000)
    assert po.get(f"{API}/reports/expenses").status_code == 403


def test_amounts_are_whole_naira(app, po, seeded):
    for bad in (10.5, -5, 0, "100"):
        assert post(po, "/expenses", {"typeId": str(fuel().id), "amount": bad}).status_code == 400
    assert db.session.execute(select(func.count()).select_from(Sale)).scalar_one() == 0
