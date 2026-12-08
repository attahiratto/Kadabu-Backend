# app/services/orders.py
"""Orders: a truckload bought in Lagos for one warehouse, and its state machine.

assigned -> invoiced -> in_transit -> delivered -> received
                                         |  ^
                                         v  | recount
                                        review -> received (accept)
assigned | invoiced -> cancelled

Every action locks the order row and checks its status inside the transaction, so a
second click or a second person gets STALE_STATE. Stock is added only on `received`,
through move_stock(). Who may act comes from app/rules/deciders.py.
"""

import uuid
from datetime import timedelta

from flask import g
from sqlalchemy import func, select, text
from sqlalchemy.orm import aliased

from ..auth.middleware import current_role
from ..auth.sessions import now
from ..errors import ApiError
from ..extensions import db
from ..models import Driver, ExpenseClaim, File, Order, OrderEvent, OrderItem, Product, User, Warehouse
from ..rules import deciders
from ..rules.deciders import SessionLike
from .audit import audit
from .files import attach, file_out
from .notifications import active_users_with_role, mark_done, notify
from .paging import next_cursor, paged
from .stock import Movement, move_stock

DELAY_REASONS = ("Heavy traffic", "Truck breakdown", "Checkpoint or police stop", "Bad road or weather", "Other")
SHORT_REASONS = ("Damaged in transit", "Short-shipped by supplier", "Missing on arrival", "Other")
OPEN_STATUSES = ("assigned", "invoiced", "in_transit", "delivered", "review")


# ---------- loading and helpers ----------


def org_users() -> list[User]:
    """Everyone in the organisation, roles loaded, for the who-decides functions (loaded once per request)."""
    if "org_users" not in g:
        g.org_users = list(
            db.session.execute(select(User).where(User.organisation_id == g.user.organisation_id)).scalars()
        )
    return g.org_users


def load_order(ref: str, lock: bool = False) -> Order:
    """By UUID or KDB number, in the caller's organisation; Managers only see their warehouse (else 404)."""
    q = select(Order).where(Order.organisation_id == g.user.organisation_id)
    try:
        q = q.where(Order.id == uuid.UUID(ref))
    except ValueError:
        q = q.where(Order.number == ref.upper())
    if lock:
        q = q.with_for_update()
    order = db.session.execute(q).scalar_one_or_none()
    if order is None or (current_role() == "manager" and order.warehouse_id != g.user.warehouse_id):
        raise ApiError(404, "NOT_FOUND", "Order not found.")
    return order


def items_of(order: Order) -> list[OrderItem]:
    return list(
        db.session.execute(
            select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.product_id)
        ).scalars()
    )


def expect(order: Order, *statuses: str) -> None:
    if order.status not in statuses:
        raise ApiError(
            409, "STALE_STATE", "This order has moved on. Refresh to see its current state.", {"status": order.status}
        )


def session_like() -> SessionLike:
    return SessionLike(active_role=current_role())


def require_trip_runner(order: Order) -> None:
    if current_role() != "po" or g.user.id not in deciders.trip_runners(order, org_users()):
        raise ApiError(403, "NOT_YOUR_DECISION", "Only the PO who placed this order can do this.")


def event(order: Order, type_: str, text_: str, file_id=None, data=None, actor_id=...) -> None:
    db.session.add(
        OrderEvent(
            order_id=order.id,
            actor_id=g.user.id if actor_id is ... else actor_id,
            type=type_,
            text=text_,
            file_id=file_id,
            data=data,
        )
    )


def changed(order: Order) -> None:
    order.version += 1


def warehouse_managers(order: Order) -> list[User]:
    return [u for u in org_users() if u.is_active and u.has_role("manager") and u.warehouse_id == order.warehouse_id]


def owners() -> list[User]:
    return active_users_with_role("owner")


def by_id(user_id) -> User | None:
    return next((u for u in org_users() if u.id == user_id), None)


def wh_name(order: Order) -> str:
    return db.session.get(Warehouse, order.warehouse_id).name


def match_lines(order_items: list[OrderItem], lines: list, field: str) -> dict:
    """The body must give one figure for every product on the order, and nothing else."""
    sent = {line.productId: getattr(line, field) for line in lines}
    if len(sent) != len(lines) or set(sent) != {i.product_id for i in order_items}:
        raise ApiError(400, "VALIDATION", "Give a figure for every product on the order, once each.")
    return sent


# ---------- actions ----------


def place(warehouse_id, driver_id, new_driver, lines, note, eta) -> Order:
    wh = db.session.get(Warehouse, warehouse_id)
    if wh is None or wh.archived_at is not None or wh.organisation_id != g.user.organisation_id:
        raise ApiError(400, "VALIDATION", "Choose an active warehouse.")
    if driver_id is not None:
        driver = db.session.get(Driver, driver_id)
        if driver is None or driver.organisation_id != g.user.organisation_id:
            raise ApiError(400, "VALIDATION", "Driver not found.")
    elif new_driver is not None:
        driver = upsert_driver(new_driver.name, new_driver.phone)
    else:
        raise ApiError(400, "VALIDATION", "Choose a driver or add a new one.")
    qty = {line.productId: line.qty for line in lines}
    if len(qty) != len(lines):
        raise ApiError(400, "VALIDATION", "Each product can appear only once.")
    products = (
        db.session.execute(
            select(Product).where(
                Product.id.in_(qty), Product.organisation_id == g.user.organisation_id, Product.archived_at.is_(None)
            )
        )
        .scalars()
        .all()
    )
    if len(products) != len(qty):
        raise ApiError(400, "VALIDATION", "Every product must be active.")
    if eta is not None and eta <= now():
        raise ApiError(400, "VALIDATION", "The expected date must be in the future.")

    n = db.session.execute(text("SELECT nextval('order_number_seq')")).scalar_one()
    order = Order(
        number=f"KDB-{n:04d}", warehouse_id=wh.id, driver_id=driver.id, placed_by=g.user.id, note=note, eta=eta
    )
    db.session.add(order)
    db.session.flush()
    db.session.add_all(OrderItem(order_id=order.id, product_id=p, qty_ordered=q) for p, q in qty.items())
    total = sum(qty.values())
    event(order, "placed", f"{g.user.name} placed the order: {total} packs for {wh.name}.")
    notify(
        warehouse_managers(order) + owners(),
        "order",
        f"{g.user.name} placed {order.number}: {total} packs for {wh.name}.",
        order_id=order.id,
    )
    audit("order.place", "order", order.id, {"number": order.number, "packs": total})
    db.session.commit()
    return order


def upsert_driver(name: str, phone: str) -> Driver:
    existing = db.session.execute(
        select(Driver).where(Driver.organisation_id == g.user.organisation_id, Driver.phone == phone)
    ).scalar_one_or_none()
    if existing:
        return existing
    d = Driver(name=name, phone=phone, created_by=g.user.id)
    db.session.add(d)
    db.session.flush()
    return d


def upload_invoice(ref: str, file_id) -> Order:
    order = load_order(ref, lock=True)
    require_trip_runner(order)
    expect(order, "assigned")
    f = attach(file_id, "invoice", "order", order.id)
    order.status, order.invoiced_at = "invoiced", now()
    changed(order)
    event(order, "invoice", f"{g.user.name} uploaded the invoice.", file_id=f.id)
    audit("order.invoice", "order", order.id, {"file_id": str(f.id)})
    db.session.commit()
    return order


def depart(ref: str, eta) -> Order:
    order = load_order(ref, lock=True)
    require_trip_runner(order)
    expect(order, "invoiced")
    t = now()
    if eta is not None and eta <= t:
        raise ApiError(400, "VALIDATION", "The expected arrival must be in the future.")
    order.status, order.departed_at, order.eta = "in_transit", t, eta or t + timedelta(days=2)
    changed(order)
    driver = db.session.get(Driver, order.driver_id)
    event(order, "departed", f"{g.user.name} reported the driver left Lagos.")
    notify(
        warehouse_managers(order),
        "road",
        f"{order.number} left Lagos for {wh_name(order)}. Driver {driver.name}, {driver.phone}.",
        order_id=order.id,
    )
    audit("order.depart", "order", order.id, {"eta": order.eta.isoformat()})
    db.session.commit()
    return order


def report_delay(ref: str, reason: str, eta, note) -> Order:
    order = load_order(ref, lock=True)
    require_trip_runner(order)
    expect(order, "in_transit")
    if eta is not None:
        if eta <= now():
            raise ApiError(400, "VALIDATION", "The new expected arrival must be in the future.")
        order.eta = eta
    changed(order)
    event(
        order,
        "delay",
        f"{g.user.name} reported a delay: {reason}.",
        data={"reason": reason, "note": note, "eta": eta.isoformat() if eta else None},
    )
    notify(warehouse_managers(order) + owners(), "delay", f"{order.number} is delayed: {reason}.", order_id=order.id)
    audit("order.delay", "order", order.id, {"reason": reason})
    db.session.commit()
    return order


def arrive(ref: str, lines, counter_id) -> Order:
    order = load_order(ref, lock=True)
    require_trip_runner(order)
    expect(order, "in_transit")
    items = items_of(order)
    handed = match_lines(items, lines, "handed")
    for i in items:
        if not 0 <= handed[i.product_id] <= i.qty_ordered:
            raise ApiError(400, "VALIDATION", "Handed over can't be more than ordered.")
    order.handover_by = g.user.id
    counter = by_id(counter_id)
    if counter is None or not deciders.can_be_counter(order, counter):
        raise ApiError(
            400,
            "VALIDATION",
            "Choose an active Manager of this warehouse who didn't place or receive this order from the driver.",
            {"fields": [{"field": "counterId", "problem": "invalid"}]},
        )
    for i in items:
        i.qty_handed = handed[i.product_id]
    order.status, order.arrived_at, order.counter_id = "delivered", now(), counter.id
    changed(order)
    total_h, total_o = sum(handed.values()), sum(i.qty_ordered for i in items)
    event(
        order,
        "arrived",
        f"{g.user.name} recorded the truck's arrival: {total_h} of {total_o} packs handed over.",
        data={"handed": {str(k): v for k, v in handed.items()}, "counter_id": str(counter.id)},
    )
    notify([counter], "delivered", f"{order.number} has arrived at {wh_name(order)}. Count it now.", order_id=order.id)
    notify(
        owners(), "delivered", f"{order.number} arrived: {total_h} of {total_o} packs handed over.", order_id=order.id
    )
    if total_h < total_o:
        notify(
            owners(),
            "alert",
            f"The driver handed over {total_o - total_h} fewer packs than ordered on {order.number}.",
            order_id=order.id,
        )
    audit("order.arrive", "order", order.id, {"handed": total_h, "ordered": total_o})
    db.session.commit()
    return order


def count(ref: str, lines, reason, note, file_id) -> Order:
    order = load_order(ref, lock=True)
    expect(order, "delivered")
    if not deciders.can_count(g.user, session_like(), order):
        raise ApiError(403, "NOT_YOUR_DECISION", "Only the Manager chosen to count this order can count it.")
    items = items_of(order)
    counted = match_lines(items, lines, "counted")
    for i in items:
        if not 0 <= counted[i.product_id] <= i.qty_handed:
            raise ApiError(400, "VALIDATION", "Counted can't be more than what the driver handed over.")
    for i in items:
        i.qty_counted = counted[i.product_id]
    t = now()
    order.counted_at = t
    changed(order)
    data = {"counted": {str(k): v for k, v in counted.items()}}
    total_c, total_o = sum(counted.values()), sum(i.qty_ordered for i in items)
    mark_done("Counted", user_ids=[g.user.id], kinds=["delivered"], order_id=order.id)

    if all(counted[i.product_id] == i.qty_ordered for i in items):
        receive(order, items)
        event(order, "counted", f"{g.user.name} counted {total_c} packs. All match.", data=data)
        notify(
            [u for u in [by_id(order.placed_by)] if u] + owners(),
            "received",
            f"{order.number} received in full at {wh_name(order)}: {total_c} packs added to stock.",
            order_id=order.id,
        )
        audit("order.count", "order", order.id, {"counted": total_c, "result": "received"})
    else:
        if reason is None:
            raise ApiError(
                400,
                "VALIDATION",
                "Say why packs are missing.",
                {"fields": [{"field": "reason", "problem": "required"}]},
            )
        f = attach(file_id, "damage", "order", order.id)
        order.status = "review"
        order.review_reason, order.review_note, order.review_by, order.review_at = reason, note, g.user.id, t
        event(
            order,
            "mismatch",
            f"{g.user.name} counted {total_c} of {total_o} packs: {reason}.",
            file_id=f.id,
            data={**data, "reason": reason, "note": note},
        )
        deciders_ids = deciders.mismatch_deciders(order, items, org_users())
        decider_users = [u for u in org_users() if u.id in deciders_ids]
        notify(
            decider_users,
            "alert",
            f"{order.number} is {total_o - total_c} packs short. Review the mismatch.",
            order_id=order.id,
        )
        notify(
            [o for o in owners() if o.id not in deciders_ids],
            "alert",
            f"{order.number} is {total_o - total_c} packs short ({reason}). Waiting for the PO's decision.",
            order_id=order.id,
        )
        audit("order.count", "order", order.id, {"counted": total_c, "result": "review", "reason": reason})
    db.session.commit()
    return order


def receive(order: Order, items: list[OrderItem]) -> None:
    """Add the counted packs to stock, in the same transaction as the status change."""
    move_stock(
        [
            Movement(
                order.warehouse_id,
                i.product_id,
                i.qty_counted,
                "delivery",
                reason=f"Order {order.number}",
                links={"order_id": order.id},
                requested_by=order.counter_id,
                approved_by=order.decided_by if order.status == "review" else None,
            )
            for i in items
            if i.qty_counted
        ]
    )
    order.status, order.received_at = "received", now()


def review(ref: str, decision: str, note) -> Order:
    order = load_order(ref, lock=True)
    expect(order, "review")
    items = items_of(order)
    if not deciders.can_decide_mismatch(g.user, session_like(), order, items, org_users()):
        raise ApiError(403, "NOT_YOUR_DECISION", "This mismatch is not yours to decide.")
    deciders_ids = deciders.mismatch_deciders(order, items, org_users())
    order.decided_by, order.decided_at = g.user.id, now()
    counter = by_id(order.counter_id)
    changed(order)
    if decision == "accept":
        order.decision = "accepted"
        total = sum(i.qty_counted or 0 for i in items)
        receive(order, items)
        event(
            order, "accepted", f"{g.user.name} accepted the count: {total} packs added to stock.", data={"note": note}
        )
        notify(
            [u for u in [counter] if u] + owners(),
            "received",
            f"{g.user.name} accepted the count on {order.number}. {total} packs added to stock.",
            order_id=order.id,
        )
        mark_done("Accepted", user_ids=deciders_ids, kinds=["alert"], order_id=order.id)
    else:
        order.decision = "recount"
        previous = {
            "counted": {str(i.product_id): i.qty_counted for i in items},
            "reason": order.review_reason,
            "note": order.review_note,
            "by": str(order.review_by) if order.review_by else None,
        }
        for i in items:
            i.qty_counted = None
        order.status, order.counted_at = "delivered", None
        order.review_reason = order.review_note = order.review_by = order.review_at = None
        event(order, "recount", f"{g.user.name} asked for a recount.", data={"note": note, "previous": previous})
        notify(
            [u for u in [counter] if u],
            "delivered",
            f"Count {order.number} again: {g.user.name} asked for a recount.",
            order_id=order.id,
        )
        mark_done("Recount asked", user_ids=deciders_ids, kinds=["alert"], order_id=order.id)
    audit(f"order.mismatch.{decision}", "order", order.id, {"note": note})
    db.session.commit()
    return order


def cancel(ref: str, reason: str) -> Order:
    order = load_order(ref, lock=True)
    require_trip_runner(order)
    expect(order, "assigned", "invoiced")
    order.status, order.cancelled_at, order.cancel_reason = "cancelled", now(), reason
    changed(order)
    event(order, "cancelled", f"{g.user.name} cancelled the order: {reason}.")
    notify(warehouse_managers(order) + owners(), "info", f"{order.number} was cancelled: {reason}.", order_id=order.id)
    audit("order.cancel", "order", order.id, {"reason": reason})
    db.session.commit()
    return order


def change_counter(ref: str, counter_id) -> Order:
    """When the chosen counter leaves or moves, the order would otherwise be stuck (audit M7)."""
    order = load_order(ref, lock=True)
    require_trip_runner(order)
    expect(order, "delivered")
    new = by_id(counter_id)
    if new is None or new.id == order.counter_id or not deciders.can_be_counter(order, new):
        raise ApiError(
            400,
            "VALIDATION",
            "Choose another active Manager of this warehouse who didn't place or receive this order.",
            {"fields": [{"field": "counterId", "problem": "invalid"}]},
        )
    old_id = order.counter_id
    order.counter_id = new.id
    changed(order)
    event(
        order,
        "note",
        f"{g.user.name} asked {new.name} to count instead.",
        data={"old_counter": str(old_id) if old_id else None, "new_counter": str(new.id)},
    )
    if old_id:
        mark_done("Reassigned", user_ids=[old_id], kinds=["delivered"], order_id=order.id)
    notify([new], "delivered", f"Count {order.number} at {wh_name(order)}: you're now the counter.", order_id=order.id)
    audit("order.counter", "order", order.id, {"from": str(old_id) if old_id else None, "to": str(new.id)})
    db.session.commit()
    return order


def post_message(ref: str, text_: str) -> Order:
    """A note on the order's thread from anyone who can see the order. Tells the others involved."""
    order = load_order(ref)
    event(order, "message", text_)
    people = [by_id(order.placed_by), by_id(order.counter_id)] + warehouse_managers(order)
    notify(
        [u for u in people if u and u.is_active],
        "info",
        f"{g.user.name} on {order.number}: {text_[:140]}",
        order_id=order.id,
    )
    audit("order.message", "order", order.id)
    db.session.commit()
    return order


# ---------- reading ----------


def can_flags(order: Order, items: list[OrderItem]) -> dict:
    role, users = current_role(), org_users()
    runner = role == "po" and g.user.id in deciders.trip_runners(order, users)
    return {
        "uploadInvoice": runner and order.status == "assigned",
        "depart": runner and order.status == "invoiced",
        "delay": runner and order.status == "in_transit",
        "arrive": runner and order.status == "in_transit",
        "cancel": runner and order.status in ("assigned", "invoiced"),
        "changeCounter": runner and order.status == "delivered",
        "count": deciders.can_count(g.user, session_like(), order),
        "decideMismatch": deciders.can_decide_mismatch(g.user, session_like(), order, items, users),
    }


def person(user_id) -> dict | None:
    u = by_id(user_id) if user_id else None
    return {"id": str(u.id), "name": u.name} if u else None


def order_detail(order: Order) -> dict:
    items = items_of(order)
    wh = db.session.get(Warehouse, order.warehouse_id)
    driver = db.session.get(Driver, order.driver_id)
    names = dict(
        db.session.execute(select(Product.id, Product.name).where(Product.id.in_([i.product_id for i in items]))).all()
    )
    files = (
        db.session.execute(
            select(File)
            .where(
                (File.entity == "order") & (File.entity_id == order.id)
                | (File.entity == "expense_claim")
                & File.entity_id.in_(select(ExpenseClaim.id).where(ExpenseClaim.order_id == order.id))
            )
            .order_by(File.created_at)
        )
        .scalars()
        .all()
    )
    actor = aliased(User)
    events = db.session.execute(
        select(OrderEvent, actor.name)
        .outerjoin(actor, actor.id == OrderEvent.actor_id)
        .where(OrderEvent.order_id == order.id)
        .order_by(OrderEvent.id)
    ).all()
    totals = {
        "ordered": sum(i.qty_ordered for i in items),
        "handed": sum(i.qty_handed for i in items) if all(i.qty_handed is not None for i in items) else None,
        "counted": sum(i.qty_counted for i in items) if all(i.qty_counted is not None for i in items) else None,
    }
    review_block = None
    if order.status == "review":
        photo = next((f for f in reversed(files) if f.kind == "damage"), None)
        dec = deciders.mismatch_deciders(order, items, org_users())
        review_block = {
            "by": person(order.review_by),
            "at": order.review_at.isoformat() if order.review_at else None,
            "reason": order.review_reason,
            "note": order.review_note,
            "photoUrl": f"/api/v1/files/{photo.id}" if photo else None,
            "shortAtHandover": totals["ordered"] - (totals["handed"] or 0),
            "shortAfterHandover": (totals["handed"] or 0) - (totals["counted"] or 0),
            "decidedBy": "owner" if deciders.short_at_handover(items) else "po",
            "deciders": [by_id(d).name for d in dec if by_id(d)],
        }

    def iso(v):
        return v.isoformat() if v else None

    return {
        "id": str(order.id),
        "number": order.number,
        "status": order.status,
        "version": order.version,
        "warehouse": {"id": str(wh.id), "name": wh.name, "city": wh.city},
        "driver": {"id": str(driver.id), "name": driver.name, "phone": driver.phone},
        "placedBy": person(order.placed_by),
        "counter": person(order.counter_id),
        "handoverBy": person(order.handover_by),
        "note": order.note,
        "milestones": {
            "placedAt": iso(order.created_at),
            "invoicedAt": iso(order.invoiced_at),
            "departedAt": iso(order.departed_at),
            "arrivedAt": iso(order.arrived_at),
            "countedAt": iso(order.counted_at),
            "receivedAt": iso(order.received_at),
            "cancelledAt": iso(order.cancelled_at),
            "eta": iso(order.eta),
        },
        "cancelReason": order.cancel_reason,
        "items": [
            {
                "productId": str(i.product_id),
                "name": names.get(i.product_id),
                "ordered": i.qty_ordered,
                "handed": i.qty_handed,
                "counted": i.qty_counted,
            }
            for i in items
        ],
        "totals": totals,
        "review": review_block,
        "decision": {"by": person(order.decided_by), "at": iso(order.decided_at), "decision": order.decision}
        if order.decided_by
        else None,
        "files": [file_out(f) for f in files],
        "events": [
            {
                "at": e.created_at.isoformat(),
                "actor": name,
                "type": e.type,
                "text": e.text,
                "fileUrl": f"/api/v1/files/{e.file_id}" if e.file_id else None,
            }
            for e, name in events
        ],
        "can": can_flags(order, items),
    }


def order_summary(order: Order, packs: int, wh_name_: str) -> dict:
    return {
        "id": str(order.id),
        "number": order.number,
        "status": order.status,
        "warehouseId": str(order.warehouse_id),
        "warehouse": wh_name_,
        "placedBy": person(order.placed_by),
        "packs": packs,
        "createdAt": order.created_at.isoformat(),
        "eta": order.eta.isoformat() if order.eta else None,
    }


def list_orders(status, warehouse_id, placed_by, needs_me, cursor, limit) -> dict:
    packs = (
        select(OrderItem.order_id, func.sum(OrderItem.qty_ordered).label("packs"))
        .group_by(OrderItem.order_id)
        .subquery()
    )
    q = (
        select(Order, packs.c.packs, Warehouse.name)
        .join(packs, packs.c.order_id == Order.id)
        .join(Warehouse, Warehouse.id == Order.warehouse_id)
        .where(Order.organisation_id == g.user.organisation_id)
    )
    if current_role() == "manager":
        q = q.where(Order.warehouse_id == g.user.warehouse_id)
    if status:
        q = q.where(Order.status == status)
    if warehouse_id:
        q = q.where(Order.warehouse_id == warehouse_id)
    if placed_by:
        q = q.where(Order.placed_by == placed_by)
    if needs_me:
        q = q.where(Order.status == "review")
    q = paged(q, Order, cursor)
    if needs_me:  # few orders are ever in review: filter all of them with the rule function, then page
        sess = session_like()
        rows = [
            r
            for r in db.session.execute(q).all()
            if deciders.can_decide_mismatch(g.user, sess, r[0], items_of(r[0]), org_users())
        ][: limit + 1]
    else:
        rows = db.session.execute(q.limit(limit + 1)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    nxt = next_cursor(rows[-1][0]) if more and rows else None
    return {"items": [order_summary(o, p, w) for o, p, w in rows], "nextCursor": nxt}


def candidate_counters(order: Order) -> list[dict]:
    """Managers the PO may choose at arrival (already excludes the placer and the person recording)."""
    probe = type("P", (), {})()
    probe.warehouse_id, probe.placed_by, probe.handover_by = order.warehouse_id, order.placed_by, g.user.id
    return [{"id": str(u.id), "name": u.name} for u in org_users() if deciders.can_be_counter(probe, u)]


def drivers() -> list[dict]:
    rows = db.session.execute(
        select(Driver).where(Driver.organisation_id == g.user.organisation_id).order_by(Driver.name)
    ).scalars()
    return [{"id": str(d.id), "name": d.name, "phone": d.phone} for d in rows]
