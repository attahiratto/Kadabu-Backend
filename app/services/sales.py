# app/services/sales.py
"""Point of sale: walk-in wholesalers buy at the POS Manager's warehouse.

Stock leaves the moment a sale is saved, whatever was paid. The total is computed here from
current prices. `clientRef` makes retries on weak networks safe: the same user repeating the
same body gets the original sale; a different body or another user gets IDEMPOTENCY_CONFLICT.
Payments are never edited; a wrong sale is voided (POS asks, a PO approves, stock goes back).
"""

import hashlib
import json
import uuid
from datetime import datetime, time
from zoneinfo import ZoneInfo

from flask import current_app, g
from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError

from ..auth.middleware import current_role
from ..auth.sessions import now
from ..errors import ApiError
from ..extensions import db
from ..models import Customer, Organisation, Product, Sale, SaleItem, SalePayment, User, Warehouse
from ..rules import deciders
from ..rules.deciders import SessionLike
from ..rules.permissions import WAREHOUSE_SCOPED
from .audit import audit
from .notifications import active_users_with_role, mark_done, notify
from .paging import next_cursor, paged
from .stock import Movement, cover_shortfalls, move_stock


def naira(n: int) -> str:
    return f"₦{n:,}"


def body_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def session_like() -> SessionLike:
    return SessionLike(active_role=current_role())


def own_warehouse() -> Warehouse:
    wh = db.session.get(Warehouse, g.user.warehouse_id) if g.user.warehouse_id else None
    if wh is None or wh.archived_at is not None:
        raise ApiError(400, "VALIDATION", "You need an active warehouse to sell.")
    return wh


def load_sale(ref: str, lock: bool = False) -> Sale:
    """By UUID or S- number, in the caller's organisation; POS only see their warehouse (else 404)."""
    q = select(Sale).where(Sale.organisation_id == g.user.organisation_id)
    try:
        q = q.where(Sale.id == uuid.UUID(ref))
    except ValueError:
        q = q.where(Sale.number == ref.upper())
    if lock:
        q = q.with_for_update()
    sale = db.session.execute(q).scalar_one_or_none()
    if sale is None or (current_role() in WAREHOUSE_SCOPED and sale.warehouse_id != g.user.warehouse_id):
        raise ApiError(404, "NOT_FOUND", "Sale not found.")
    return sale


def is_client_ref_clash(e: IntegrityError, index: str) -> bool:
    return getattr(getattr(e.orig, "diag", None), "constraint_name", None) == index


# ---------- customers ----------


def find_or_create_customer(warehouse_id, name: str, phone: str | None) -> Customer:
    if phone:
        existing = db.session.execute(
            select(Customer).where(Customer.warehouse_id == warehouse_id, Customer.phone == phone)
        ).scalar_one_or_none()
        if existing:
            return existing
    c = Customer(name=name, phone=phone, warehouse_id=warehouse_id, created_by=g.user.id)
    db.session.add(c)
    db.session.flush()
    return c


def owed_by_customer(customer_ids) -> dict:
    rows = db.session.execute(
        select(Sale.customer_id, func.sum(Sale.total_naira - Sale.paid_naira))
        .where(Sale.customer_id.in_(list(customer_ids)), Sale.voided_at.is_(None))
        .group_by(Sale.customer_id)
    ).all()
    return {c: int(n) for c, n in rows}


def customer_out(c: Customer, owed: int = 0) -> dict:
    return {"id": str(c.id), "name": c.name, "phone": c.phone, "owed": owed}


def search_customers(q: str | None, limit: int = 20) -> list[dict]:
    wh = own_warehouse()
    stmt = select(Customer).where(Customer.warehouse_id == wh.id)
    if q:
        like = f"%{q.replace('%', '').replace('_', '')}%"
        stmt = stmt.where(or_(Customer.name.ilike(like), Customer.phone.ilike(like)))
    rows = list(db.session.execute(stmt.order_by(Customer.name).limit(limit)).scalars())
    owed = owed_by_customer([c.id for c in rows])
    return [customer_out(c, owed.get(c.id, 0)) for c in rows]


def add_customer(name: str, phone: str | None) -> Customer:
    wh = own_warehouse()
    c = find_or_create_customer(wh.id, name, phone)
    audit("customer.add", "customer", c.id, {"name": name})
    db.session.commit()
    return c


# ---------- making a sale ----------


def make_sale(body, recorded_at=None) -> tuple[Sale, bool]:
    """Returns (sale, created). A repeat of the same request returns the original sale.

    recorded_at is set for a sale made offline and synced later (see services/sync.py). Then the
    sale keeps the phone's time, and if the system shows too little stock the sale is still kept:
    the gap is recorded as a shortfall and the POs are told (sale.shortfall lists it).
    """
    digest = body_hash(body.model_dump(mode="json"))
    earlier = _earlier_sale(body.clientRef, digest)
    if earlier is not None:
        return earlier, False
    try:
        sale = _new_sale(body, digest, recorded_at)
        db.session.commit()
        return sale, True
    except IntegrityError as e:
        db.session.rollback()
        if not is_client_ref_clash(e, "sales_client_ref"):
            raise
        earlier = _earlier_sale(body.clientRef, digest)  # the same request arrived twice at once
        if earlier is None:
            raise
        return earlier, False


def _earlier_sale(client_ref: str, digest: str) -> Sale | None:
    rows = list(
        db.session.execute(
            select(Sale).where(Sale.organisation_id == g.user.organisation_id, Sale.client_ref == client_ref)
        ).scalars()
    )
    if not rows:
        return None
    mine = next((s for s in rows if s.sold_by == g.user.id), None)
    if mine is None or mine.request_hash != digest:
        raise ApiError(409, "IDEMPOTENCY_CONFLICT", "This sale reference was already used for a different sale.")
    return mine


def _new_sale(body, digest: str, recorded_at=None) -> Sale:
    wh = own_warehouse()
    qty = {line.productId: line.qty for line in body.items}
    if len(qty) != len(body.items):
        raise ApiError(400, "VALIDATION", "Each product can appear only once.")
    products = {
        p.id: p
        for p in db.session.execute(
            select(Product).where(
                Product.id.in_(qty), Product.organisation_id == g.user.organisation_id, Product.archived_at.is_(None)
            )
        ).scalars()
    }
    if len(products) != len(qty):
        raise ApiError(400, "VALIDATION", "Every product must be one we still sell.")
    total = sum(products[p].price_naira * q for p, q in qty.items())
    if total <= 0:
        raise ApiError(400, "VALIDATION", "The sale total must be more than zero.")

    customer = None
    if body.customerId is not None:
        customer = db.session.get(Customer, body.customerId)
        if customer is None or customer.warehouse_id != wh.id:
            raise ApiError(400, "VALIDATION", "Customer not found at this warehouse.")
    elif body.newCustomer is not None:
        customer = find_or_create_customer(wh.id, body.newCustomer.name, body.newCustomer.phone)

    paid = body.payment.amount if body.payment else 0
    if body.payMode == "full" and paid != total:
        raise ApiError(400, "VALIDATION", f"Full payment must be {naira(total)}.", {"total": total})
    if body.payMode == "deposit" and not 0 < paid < total:
        raise ApiError(
            400, "VALIDATION", f"A deposit must be more than ₦0 and less than {naira(total)}.", {"total": total}
        )
    if body.payMode == "later":
        if body.payment is not None:
            raise ApiError(400, "VALIDATION", "Pay later takes no payment now.")
        if customer is None:
            raise ApiError(400, "VALIDATION", "Pay later needs a named customer.")
    if customer is None and body.payMode != "full":
        raise ApiError(400, "VALIDATION", "A walk-in customer must pay in full.")

    n = db.session.execute(text("SELECT nextval('sale_number_seq')")).scalar_one()
    sale = Sale(
        number=f"S-{n}",
        warehouse_id=wh.id,
        sold_by=g.user.id,
        customer_id=customer.id if customer else None,
        total_naira=total,
        paid_naira=paid,
        pay_mode=body.payMode,
        client_ref=body.clientRef,
        request_hash=digest,
    )
    if recorded_at is not None:
        sale.created_at, sale.synced_at = recorded_at, now()
    db.session.add(sale)
    db.session.flush()
    db.session.add_all(
        SaleItem(sale_id=sale.id, product_id=p, qty=q, price_naira=products[p].price_naira) for p, q in qty.items()
    )
    if paid:
        db.session.add(
            SalePayment(
                sale_id=sale.id,
                amount_naira=paid,
                method=body.payment.method,
                taken_by=g.user.id,
                **({"created_at": recorded_at} if recorded_at is not None else {}),
            )
        )
    short = cover_shortfalls(wh.id, qty, sale.id, g.user.id, recorded_at) if recorded_at is not None else {}
    move_stock(
        [
            Movement(wh.id, p, -q, "sale", links={"sale_id": sale.id}, requested_by=g.user.id, at=recorded_at)
            for p, q in sorted(qty.items(), key=lambda kv: str(kv[0]))
        ]
    )
    sale.shortfall = {p: (products[p].name, n) for p, n in short.items()}
    if short:
        missing = ", ".join(f"{products[p].name} {n}" for p, n in short.items())
        notify(
            active_users_with_role("po"),
            "stock",
            f"{sale.number} was sold offline at {wh.name} by {g.user.name}, but the system had too little "
            f"stock. Short: {missing} packs. Please check the stock there.",
            sale_id=sale.id,
        )
        audit("sale.shortfall", "sale", sale.id, {"short": {str(p): n for p, n in short.items()}})
    packs = sum(qty.values())
    who = customer.name if customer else "a walk-in customer"
    notify(
        active_users_with_role("owner"),
        "sold",
        f"{g.user.name} sold {packs} packs to {who} for {naira(total)}, {naira(paid)} paid.",
        sale_id=sale.id,
    )
    audit("sale.make", "sale", sale.id, {"number": sale.number, "total": total, "paid": paid})
    return sale


# ---------- balance payments ----------


def take_payment(ref: str, body) -> tuple[Sale, bool]:
    digest = body_hash({"sale": ref, **body.model_dump(mode="json")})
    earlier = _earlier_payment(body.clientRef, digest)
    if earlier is not None:
        return db.session.get(Sale, earlier.sale_id), False
    try:
        sale = _new_payment(ref, body, digest)
        db.session.commit()
        return sale, True
    except IntegrityError as e:
        db.session.rollback()
        if not is_client_ref_clash(e, "sp_client_ref"):
            raise
        earlier = _earlier_payment(body.clientRef, digest)
        if earlier is None:
            raise
        return db.session.get(Sale, earlier.sale_id), False


def _earlier_payment(client_ref: str, digest: str) -> SalePayment | None:
    rows = list(
        db.session.execute(
            select(SalePayment)
            .join(Sale, Sale.id == SalePayment.sale_id)
            .where(Sale.organisation_id == g.user.organisation_id, SalePayment.client_ref == client_ref)
        ).scalars()
    )
    if not rows:
        return None
    mine = next((p for p in rows if p.taken_by == g.user.id), None)
    if mine is None or mine.request_hash != digest:
        raise ApiError(409, "IDEMPOTENCY_CONFLICT", "This payment reference was already used for a different payment.")
    return mine


def _new_payment(ref: str, body, digest: str) -> Sale:
    sale = load_sale(ref, lock=True)
    if sale.voided_at is not None:
        raise ApiError(409, "STALE_STATE", "This sale was voided.")
    balance = sale.total_naira - sale.paid_naira
    if balance <= 0:
        raise ApiError(409, "STALE_STATE", "This sale is already fully paid.")
    if body.amount > balance:
        raise ApiError(400, "VALIDATION", f"Only {naira(balance)} is still owed.", {"balance": balance})
    db.session.add(
        SalePayment(
            sale_id=sale.id,
            amount_naira=body.amount,
            method=body.method,
            taken_by=g.user.id,
            client_ref=body.clientRef,
            request_hash=digest,
        )
    )
    sale.paid_naira += body.amount
    db.session.flush()
    left = sale.total_naira - sale.paid_naira
    notify(
        active_users_with_role("owner"),
        "sold",
        f"{g.user.name} took {naira(body.amount)} on {sale.number}. "
        + ("Fully paid." if left == 0 else f"{naira(left)} still owed."),
        sale_id=sale.id,
    )
    audit("sale.payment", "sale", sale.id, {"amount": body.amount, "balance": left})
    return sale


# ---------- voiding ----------


def deciding_pos(sale: Sale) -> list[User]:
    return [u for u in active_users_with_role("po") if u.id != sale.void_requested_by]


def request_void(ref: str, reason: str) -> Sale:
    sale = load_sale(ref, lock=True)
    if sale.voided_at is not None:
        raise ApiError(409, "STALE_STATE", "This sale was already voided.")
    if sale.void_requested_at is not None:
        raise ApiError(409, "STALE_STATE", "A void has already been asked for on this sale.")
    sale.void_requested_by, sale.void_requested_at, sale.void_request_reason = g.user.id, now(), reason
    wh = db.session.get(Warehouse, sale.warehouse_id)
    notify(
        deciding_pos(sale),
        "void",
        f"{g.user.name} asked to void {sale.number} at {wh.name} ({naira(sale.total_naira)}): {reason}. "
        "Approve or reject.",
        sale_id=sale.id,
    )
    audit("sale.void_request", "sale", sale.id, {"reason": reason})
    db.session.commit()
    return sale


def decide_void(ref: str, approve: bool, note: str | None) -> Sale:
    sale = load_sale(ref, lock=True)
    if sale.voided_at is not None or sale.void_requested_at is None:
        raise ApiError(409, "STALE_STATE", "There is no void waiting on this sale. Refresh to see it.")
    if not deciders.can_decide_void(g.user, session_like(), sale):
        raise ApiError(403, "NOT_YOUR_DECISION", "Another PO has to decide a void you asked for.")
    requester = db.session.get(User, sale.void_requested_by)
    if approve:
        items = list(db.session.execute(select(SaleItem).where(SaleItem.sale_id == sale.id)).scalars())
        move_stock(
            [
                Movement(
                    sale.warehouse_id,
                    i.product_id,
                    i.qty,
                    "sale_void",
                    reason=sale.void_request_reason,
                    links={"sale_id": sale.id},
                    requested_by=sale.void_requested_by,
                    approved_by=g.user.id,
                )
                for i in items
            ]
        )
        sale.voided_at, sale.voided_by = now(), g.user.id
        sale.void_reason, sale.void_note = sale.void_request_reason, note
        outcome = "Approved"
        text_ = f"{g.user.name} voided {sale.number}. The packs are back in stock."
        if sale.paid_naira:
            text_ += f" Refund {naira(sale.paid_naira)} in person."
        notify(
            active_users_with_role("owner") + ([requester] if requester else []),
            "void",
            text_,
            sale_id=sale.id,
        )
    else:
        outcome = "Rejected"
        sale.void_requested_by = sale.void_requested_at = sale.void_request_reason = None
        notify(
            [requester] if requester else [],
            "void",
            f"{g.user.name} rejected voiding {sale.number}." + (f" Note: {note}" if note else ""),
            sale_id=sale.id,
        )
    mark_done(outcome, kinds=["void"], sale_id=sale.id)
    audit(f"sale.void_{outcome.lower()}", "sale", sale.id, {"note": note})
    db.session.commit()
    return sale


# ---------- reading ----------


def sale_out(sale: Sale) -> dict:
    """The sale with everything the 80 mm receipt prints."""
    items = list(
        db.session.execute(
            select(SaleItem, Product.name)
            .join(Product, Product.id == SaleItem.product_id)
            .where(SaleItem.sale_id == sale.id)
            .order_by(Product.name)
        ).all()
    )
    payments = list(
        db.session.execute(
            select(SalePayment).where(SalePayment.sale_id == sale.id).order_by(SalePayment.created_at)
        ).scalars()
    )
    wh = db.session.get(Warehouse, sale.warehouse_id)
    org = db.session.get(Organisation, sale.organisation_id)
    seller = db.session.get(User, sale.sold_by)
    customer = db.session.get(Customer, sale.customer_id) if sale.customer_id else None
    return {
        "id": str(sale.id),
        "number": sale.number,
        "business": org.name,
        "warehouse": {"id": str(wh.id), "name": wh.name, "city": wh.city, "state": wh.state},
        "at": sale.created_at.isoformat(),
        "servedBy": seller.name,
        "customer": customer_out(customer) if customer else None,
        "payMode": sale.pay_mode,
        "lines": [
            {
                "productId": str(i.product_id),
                "product": name,
                "qty": i.qty,
                "price": i.price_naira,
                "lineTotal": i.qty * i.price_naira,
            }
            for i, name in items
        ],
        "total": sale.total_naira,
        "payments": [{"amount": p.amount_naira, "method": p.method, "at": p.created_at.isoformat()} for p in payments],
        "paid": sale.paid_naira,
        "balance": sale.total_naira - sale.paid_naira if sale.voided_at is None else 0,
        "voided": {
            "at": sale.voided_at.isoformat(),
            "reason": sale.void_reason,
            "note": sale.void_note,
        }
        if sale.voided_at
        else None,
        "voidRequest": {
            "at": sale.void_requested_at.isoformat(),
            "reason": sale.void_request_reason,
            "by": db.session.get(User, sale.void_requested_by).name,
        }
        if sale.void_requested_at and not sale.voided_at
        else None,
        "can": {
            "takePayment": current_role() == "pos" and sale.voided_at is None and sale.paid_naira < sale.total_naira,
            "askVoid": current_role() == "pos" and sale.voided_at is None and sale.void_requested_at is None,
            "decideVoid": deciders.can_decide_void(g.user, session_like(), sale),
        },
    }


def _scoped(q, warehouse_id):
    q = q.where(Sale.organisation_id == g.user.organisation_id)
    if current_role() in WAREHOUSE_SCOPED:
        if warehouse_id is not None and warehouse_id != g.user.warehouse_id:
            raise ApiError(404, "NOT_FOUND", "Warehouse not found.")
        return q.where(Sale.warehouse_id == g.user.warehouse_id)
    return q.where(Sale.warehouse_id == warehouse_id) if warehouse_id else q


def sale_summary(sale: Sale, customer_name: str | None) -> dict:
    return {
        "id": str(sale.id),
        "number": sale.number,
        "at": sale.created_at.isoformat(),
        "warehouseId": str(sale.warehouse_id),
        "customer": customer_name,
        "total": sale.total_naira,
        "paid": sale.paid_naira,
        "balance": sale.total_naira - sale.paid_naira if sale.voided_at is None else 0,
        "voided": sale.voided_at is not None,
        "voidRequested": sale.void_requested_at is not None and sale.voided_at is None,
    }


def list_sales(warehouse_id, from_, to, cursor, limit) -> dict:
    q = _scoped(select(Sale, Customer.name).outerjoin(Customer, Customer.id == Sale.customer_id), warehouse_id)
    if from_:
        q = q.where(Sale.created_at >= from_)
    if to:
        q = q.where(Sale.created_at < to)
    rows = db.session.execute(paged(q, Sale, cursor).limit(limit + 1)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [sale_summary(s, c) for s, c in rows],
        "nextCursor": next_cursor(rows[-1][0]) if more and rows else None,
    }


def owed(warehouse_id) -> dict:
    q = _scoped(
        select(Sale, Customer.name, Customer.phone).outerjoin(Customer, Customer.id == Sale.customer_id),
        warehouse_id,
    ).where(Sale.paid_naira < Sale.total_naira, Sale.voided_at.is_(None))
    rows = db.session.execute(q.order_by(Sale.created_at, Sale.id).limit(500)).all()
    items = [
        {**sale_summary(s, name), "customerPhone": phone, "balance": s.total_naira - s.paid_naira}
        for s, name, phone in rows
    ]
    return {"items": items, "totalOwed": sum(x["balance"] for x in items)}


def pending_voids() -> dict:
    q = (
        select(Sale, Customer.name)
        .outerjoin(Customer, Customer.id == Sale.customer_id)
        .where(
            Sale.organisation_id == g.user.organisation_id,
            Sale.void_requested_at.is_not(None),
            Sale.voided_at.is_(None),
        )
        .order_by(Sale.void_requested_at)
    )
    return {"items": [sale_out(s) for s, _ in db.session.execute(q).all()]}


def sales_today() -> dict:
    """Owner overview: sold, collected and still owed on today's sales, per warehouse (Lagos day)."""
    tz = ZoneInfo(current_app.config.get("DISPLAY_TZ", "Africa/Lagos"))
    start = datetime.combine(now().astimezone(tz).date(), time.min, tzinfo=tz)
    sold = db.session.execute(
        select(
            Sale.warehouse_id,
            func.count(),
            func.sum(Sale.total_naira),
            func.sum(Sale.total_naira - Sale.paid_naira),
        )
        .where(Sale.organisation_id == g.user.organisation_id, Sale.created_at >= start, Sale.voided_at.is_(None))
        .group_by(Sale.warehouse_id)
    ).all()
    collected = dict(
        db.session.execute(
            select(Sale.warehouse_id, func.sum(SalePayment.amount_naira))
            .join(Sale, Sale.id == SalePayment.sale_id)
            .where(
                Sale.organisation_id == g.user.organisation_id,
                SalePayment.created_at >= start,
                Sale.voided_at.is_(None),
            )
            .group_by(Sale.warehouse_id)
        ).all()
    )
    names = dict(
        db.session.execute(
            select(Warehouse.id, Warehouse.name).where(Warehouse.organisation_id == g.user.organisation_id)
        ).all()
    )
    by_wh = {w: {"sales": 0, "sold": 0, "owedOnTodaysSales": 0} for w in names}
    for w, n, total, left in sold:
        by_wh[w] = {"sales": n, "sold": int(total), "owedOnTodaysSales": int(left)}
    rows = [
        {"warehouseId": str(w), "warehouse": names[w], **v, "collected": int(collected.get(w, 0) or 0)}
        for w, v in by_wh.items()
    ]
    rows.sort(key=lambda r: r["warehouse"])
    return {
        "date": start.date().isoformat(),
        "warehouses": rows,
        "totals": {k: sum(r[k] for r in rows) for k in ("sales", "sold", "collected", "owedOnTodaysSales")},
    }
