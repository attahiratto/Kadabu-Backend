# tests/test_phase3_stock.py
"""Phase 3: the stock ledger. Guide rules Stock 1-6, plus audit fixes H6, M10, L10, C2, H1, M1."""

import csv
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from app.errors import ApiError
from app.extensions import db
from app.models import AuditLog, Notification, Product, Sale, SaleItem, StockLevel, StockMovement, User, Warehouse
from app.rules import deciders
from app.services.stock import Movement, ledger_differences, move_stock, run_in_transaction
from app.services.stock_cli import load_opening_stock
from tests.conftest import admin_sign_in, sign_in

API = "/api/v1"
OWNER, MUSA, ABDULLAHI = "+2348030001002", "+2348030001003", "+2348030001012"
HAUWA, SANI, AISHA, GRACE = "+2348030001006", "+2348030001007", "+2348030001010", "+2348030001011"


def ids(seeded):
    whs = seeded["warehouses"]
    products = db.session.execute(select(Product).order_by(Product.name)).scalars().all()
    return whs["Maiduguri"].id, whs["Kaduna"].id, [p.id for p in products]


def level(wh, p):
    db.session.expire_all()
    lv = db.session.get(StockLevel, (wh, p))
    return lv.packs if lv else 0


def record_sale(app, wh, seller_id, lines: dict) -> str:
    """What POST /sales will do in phase 6: one transaction for sale, items and ledger rows."""
    with app.app_context():

        def work():
            n = db.session.execute(text("SELECT nextval('sale_number_seq')")).scalar_one()
            prices = {
                p.id: p.price_naira for p in db.session.execute(select(Product).where(Product.id.in_(lines))).scalars()
            }
            total = sum(prices[p] * q for p, q in lines.items())
            sale = Sale(
                number=f"S-{n}",
                warehouse_id=wh,
                sold_by=seller_id,
                total_naira=total,
                paid_naira=total,
                pay_mode="full",
            )
            db.session.add(sale)
            db.session.flush()
            db.session.add_all(
                SaleItem(sale_id=sale.id, product_id=p, qty=q, price_naira=prices[p]) for p, q in lines.items()
            )
            move_stock([Movement(wh, p, -q, "sale", links={"sale_id": sale.id}) for p, q in lines.items()])
            return "ok"

        try:
            return run_in_transaction(work)
        except ApiError as e:
            return e.code
        finally:
            db.session.remove()


def opening(wh, packs: dict):
    move_stock([Movement(wh, p, n, "opening") for p, n in packs.items()])
    db.session.commit()


def seller(phone):
    return db.session.execute(select(User.id).where(User.phone == phone)).scalar_one()


# ---- move_stock ----


def test_first_movement_creates_the_balance_row(seeded):
    mai, _, ps = ids(seeded)
    assert db.session.get(StockLevel, (mai, ps[0])) is None
    opening(mai, {ps[0]: 40})
    assert level(mai, ps[0]) == 40


def test_ledger_row_and_balance_change_together(app, seeded):
    mai, _, ps = ids(seeded)
    opening(mai, {ps[0]: 10})
    assert record_sale(app, mai, seller(AISHA), {ps[0]: 4}) == "ok"
    assert level(mai, ps[0]) == 6
    rows = db.session.execute(select(StockMovement.delta, StockMovement.kind).order_by(StockMovement.id)).all()
    assert rows == [(10, "opening"), (-4, "sale")]


def test_failure_after_move_rolls_back_both(seeded):
    mai, _, ps = ids(seeded)
    opening(mai, {ps[0]: 10})

    def work():
        move_stock([Movement(mai, ps[1], 5, "opening")])
        raise RuntimeError("something later failed")

    with pytest.raises(RuntimeError):
        run_in_transaction(work)
    assert level(mai, ps[0]) == 10 and level(mai, ps[1]) == 0
    assert db.session.execute(select(StockMovement)).scalars().all().__len__() == 1


def test_insufficient_stock_changes_nothing(app, seeded):
    mai, _, ps = ids(seeded)
    opening(mai, {ps[0]: 10, ps[1]: 2})
    assert record_sale(app, mai, seller(AISHA), {ps[0]: 5, ps[1]: 3}) == "INSUFFICIENT_STOCK"
    assert (level(mai, ps[0]), level(mai, ps[1])) == (10, 2)
    with pytest.raises(ApiError) as e:
        move_stock([Movement(mai, ps[1], -3, "opening")])
    assert e.value.details["available"] == 2
    db.session.rollback()


def test_zero_or_fractional_delta_refused(seeded):
    mai, _, ps = ids(seeded)
    for bad in (0, 1.5, True):
        with pytest.raises(ValueError):
            move_stock([Movement(mai, ps[0], bad, "opening")])


def test_two_sales_for_the_last_packs_only_one_succeeds(app, seeded):
    mai, _, ps = ids(seeded)
    opening(mai, {ps[0]: 5})
    sid = seller(AISHA)
    barrier = threading.Barrier(2)
    results = []

    def go():
        barrier.wait()
        results.append(record_sale(app, mai, sid, {ps[0]: 5}))

    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["INSUFFICIENT_STOCK", "ok"]
    assert level(mai, ps[0]) == 0
    assert ledger_differences() == []


def test_many_sales_racing_never_oversell(app, seeded):
    mai, _, ps = ids(seeded)
    opening(mai, {ps[0]: 25})
    sid = seller(AISHA)
    barrier = threading.Barrier(12)
    results = []

    def go():
        barrier.wait()
        for _ in range(4):
            results.append(record_sale(app, mai, sid, {ps[0]: 1}))

    threads = [threading.Thread(target=go) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("ok") == 25 and results.count("INSUFFICIENT_STOCK") == 23
    assert level(mai, ps[0]) == 0 and ledger_differences() == []


def test_opposite_product_order_does_not_deadlock(app, seeded):
    """Sales listing products A,B and B,A at the same time used to deadlock (audit H6)."""
    mai, _, ps = ids(seeded)
    opening(mai, {ps[0]: 1000, ps[1]: 1000})
    sid = seller(AISHA)
    barrier = threading.Barrier(8)
    results = []

    def go(i):
        barrier.wait()
        for _ in range(10):
            lines = {ps[0]: 1, ps[1]: 1} if i % 2 else {ps[1]: 1, ps[0]: 1}
            results.append(record_sale(app, mai, sid, lines))

    threads = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results == ["ok"] * 80
    assert (level(mai, ps[0]), level(mai, ps[1])) == (920, 920)


# ---- Endpoints ----


def test_stock_levels_scoped_to_own_warehouse(app, seeded):
    mai, kad, ps = ids(seeded)
    opening(mai, {ps[0]: 7})
    grace = sign_in(app, GRACE)  # POS at Kaduna
    r = grace.get(f"{API}/stock")
    assert [w["id"] for w in r.json["warehouses"]] == [str(kad)]
    assert grace.get(f"{API}/stock?warehouse_id={mai}").status_code == 404
    hauwa = sign_in(app, HAUWA)  # Manager at Maiduguri
    items = hauwa.get(f"{API}/stock").json["warehouses"][0]["items"]
    assert {i["productId"]: i["packs"] for i in items}[str(ps[0])] == 7
    assert len(sign_in(app, OWNER).get(f"{API}/stock").json["warehouses"]) == 2


def test_admin_gets_403_on_stock(app, seeded):
    c = admin_sign_in(app, MUSA)
    assert c.get(f"{API}/stock").status_code == 403
    assert c.get(f"{API}/stock/movements").status_code == 403


@pytest.mark.parametrize("phone,status", [(OWNER, 200), (ABDULLAHI, 200), (HAUWA, 403), (AISHA, 403)])
def test_ledger_visible_to_po_and_owner_only(app, seeded, phone, status):
    assert sign_in(app, phone).get(f"{API}/stock/movements").status_code == status


def test_ledger_paging_newest_first(app, seeded):
    mai, _, ps = ids(seeded)
    opening(mai, {ps[0]: 50})
    for _ in range(5):
        record_sale(app, mai, seller(AISHA), {ps[0]: 1})
    c = sign_in(app, OWNER)
    page1 = c.get(f"{API}/stock/movements?limit=4").json
    page2 = c.get(f"{API}/stock/movements?limit=4&cursor={page1['nextCursor']}").json
    all_ids = [i["id"] for i in page1["items"] + page2["items"]]
    assert all_ids == sorted(all_ids, reverse=True) and len(all_ids) == 6 and page2["nextCursor"] is None
    assert c.get(f"{API}/stock/movements?limit=500").status_code == 400


# ---- Opening stock and ledger check ----


def test_opening_stock_loads_once(app, seeded, tmp_path):
    mai, _, ps = ids(seeded)
    f = tmp_path / "opening.csv"
    with f.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["product_id", "packs"])
        w.writerows([[ps[0], 120], [ps[1], 0], [ps[2], 30]])
    runner = app.test_cli_runner()
    r = runner.invoke(args=["opening-stock", "--warehouse", str(mai), "--file", str(f)])
    assert r.exit_code == 0, r.output
    assert (level(mai, ps[0]), level(mai, ps[2])) == (120, 30)
    again = runner.invoke(args=["opening-stock", "--warehouse", str(mai), "--file", str(f)])
    assert again.exit_code != 0 and "only be loaded once" in again.output
    assert level(mai, ps[0]) == 120
    assert db.session.execute(select(AuditLog).where(AuditLog.action == "stock.opening")).scalar_one()


def test_opening_stock_refuses_unknown_product(seeded):
    mai, _, _ = ids(seeded)
    import click

    with pytest.raises(click.ClickException):
        load_opening_stock(mai, {Warehouse().id or __import__("uuid").uuid4(): 5})


def test_ledger_check_agrees_then_detects_tampering(app, seeded):
    mai, _, ps = ids(seeded)
    opening(mai, {ps[0]: 10})
    runner = app.test_cli_runner()
    assert runner.invoke(args=["ledger-check"]).exit_code == 0
    db.session.execute(text("UPDATE stock_levels SET packs = 99"))  # someone edits the balance directly
    db.session.commit()
    r = runner.invoke(args=["ledger-check"])
    assert r.exit_code == 1 and "DIFFERENCE" in r.output
    alerts = db.session.execute(select(Notification).where(Notification.kind == "alert")).scalars().all()
    assert {a.user_id for a in alerts} == {seller(OWNER), seller(MUSA)}


def test_ledger_cannot_be_rewritten_to_hide_tampering(seeded):
    mai, _, ps = ids(seeded)
    opening(mai, {ps[0]: 10})
    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError):
        db.session.execute(text("UPDATE stock_movements SET delta = 99"))
    db.session.rollback()


# ---- Who-decides rules (audit C2, H1, M1) ----


def U(uid, *roles, wh=None, active=True):
    return SimpleNamespace(id=uid, is_active=active, warehouse_id=wh, has_role=lambda r, rs=roles: r in rs)


def S(role):
    return deciders.SessionLike(active_role=role)


def item(ordered, handed, counted=None):
    return SimpleNamespace(qty_ordered=ordered, qty_handed=handed, qty_counted=counted)


def order(**kw):
    base = {"placed_by": "po1", "counter_id": "mgr1", "handover_by": "po1", "warehouse_id": "W1", "status": "review"}
    return SimpleNamespace(**{**base, **kw})


PO1, PO2 = U("po1", "po"), U("po2", "po")
MGR1, OWNER1 = U("mgr1", "manager", wh="W1"), U("own1", "owner")
PO_MGR = U("pm", "po", "manager", wh="W1")
EVERYONE = [PO1, PO2, MGR1, OWNER1, PO_MGR]


def test_po_who_is_also_manager_cannot_count_own_order():
    o = order(placed_by="pm", handover_by="pm", counter_id="pm", status="delivered")
    assert not deciders.can_be_counter(o, PO_MGR)
    assert not deciders.can_count(PO_MGR, S("manager"), o)
    assert deciders.can_be_counter(o, MGR1)


def test_counter_never_decides_the_mismatch():
    o = order(placed_by="pm", handover_by="po2", counter_id="mgr1")
    assert "mgr1" not in deciders.mismatch_deciders(o, [item(10, 10, 8)], EVERYONE)
    o2 = order(placed_by="po1", handover_by="po1", counter_id="pm")
    po1_gone = [U("po1", "po", active=False), PO2, PO_MGR, OWNER1]
    assert deciders.mismatch_deciders(o2, [item(10, 10, 8)], po1_gone) == ["po2"]


def test_shortage_after_handover_goes_to_placing_po():
    o = order()
    items = [item(10, 10, 8)]
    assert deciders.mismatch_deciders(o, items, EVERYONE) == ["po1"]
    assert deciders.can_decide_mismatch(PO1, S("po"), o, items, EVERYONE)
    assert not deciders.can_decide_mismatch(PO2, S("po"), o, items, EVERYONE)
    assert not deciders.can_decide_mismatch(OWNER1, S("owner"), o, items, EVERYONE)


def test_shortage_at_handover_goes_to_owner_not_the_po_who_recorded_it():
    o = order()
    items = [item(10, 8, 8)]
    assert deciders.mismatch_deciders(o, items, EVERYONE) == ["own1"]
    assert not deciders.can_decide_mismatch(PO1, S("po"), o, items, EVERYONE)
    assert deciders.can_decide_mismatch(OWNER1, S("owner"), o, items, EVERYONE)


def test_trip_steps_only_by_placing_po_while_active():
    o = order(status="in_transit")
    assert deciders.trip_runners(o, EVERYONE) == ["po1"]
    gone = [U("po1", "po", active=False), PO2]
    assert deciders.trip_runners(o, gone) == ["po2"]


def test_spot_checker_cannot_manage_that_warehouse():
    assert not deciders.can_spot_check(PO_MGR, S("po"), "W1")
    assert deciders.can_spot_check(PO_MGR, S("po"), "W2")
    assert deciders.can_spot_check(PO1, S("po"), "W1")
    assert not deciders.can_spot_check(OWNER1, S("owner"), "W1")


def test_requester_cannot_approve_own_stock_request():
    req = SimpleNamespace(status="pending", requested_by="pm")
    assert not deciders.can_decide_stock_request(PO_MGR, S("po"), req)
    assert deciders.can_decide_stock_request(PO1, S("po"), req)
    assert not deciders.can_decide_stock_request(PO1, S("owner"), req)


def test_owner_cannot_approve_own_claim():
    owner_po = U("op", "owner", "po")
    assert not deciders.can_decide_expense(owner_po, S("owner"), SimpleNamespace(claimed_by="op"))
    assert deciders.can_decide_expense(OWNER1, S("owner"), SimpleNamespace(claimed_by="op"))
