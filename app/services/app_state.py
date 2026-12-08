# app/services/app_state.py
"""GET /app/state: everything the signed-in person may see, in the shape the PWA's screens use.

The app was built against one in-browser database object (`Db` in the PWA's src/types.ts).
This builds that object from the real tables, limited by the active role exactly like the
individual endpoints (Managers and POS see their own warehouse; Admins see people and setup;
POs see only their own claims). Rule flags (`can`) come from app/rules, so the app never
guesses who may act. Times are milliseconds since 1970, as the app expects.
"""

from datetime import timedelta

from flask import g
from sqlalchemy import or_, select

from ..auth.middleware import current_role
from ..auth.sessions import now
from ..extensions import db
from ..models import (
    Customer,
    Driver,
    ExpenseClaim,
    ExpenseType,
    Notification,
    Order,
    OrderEvent,
    OrderItem,
    Product,
    Sale,
    SaleItem,
    SalePayment,
    SpotCheck,
    SpotCheckLine,
    StockLevel,
    StockMovement,
    StockRequest,
    StockRequestLine,
    User,
    Warehouse,
)
from ..rules import deciders
from ..rules.deciders import SessionLike

HISTORY_DAYS = 90
NOTE_LIMIT = 100
METHOD_TO_APP = {"cash": "cash", "transfer": "transfer", "card": "pos"}


def ms(dt) -> int | None:
    return int(dt.timestamp() * 1000) if dt else None


def sid(v) -> str | None:
    return str(v) if v else None


def photo_url(file_id) -> str | None:
    return f"/api/v1/files/{file_id}?redirect=1" if file_id else None


def build() -> dict:
    me, role = g.user, current_role()
    s = SessionLike(active_role=role)
    org = me.organisation_id
    since = now() - timedelta(days=HISTORY_DAYS)
    scoped = role in ("manager", "pos")
    own_wh = me.warehouse_id

    users = list(
        db.session.execute(select(User).where(User.organisation_id == org, User.removed_at.is_(None))).scalars()
    )

    def user_out(u: User) -> dict:
        roles = sorted(u.roles, key=lambda r: ["admin", "owner", "po", "manager", "pos"].index(r))
        primary = next((r for r in roles if r != "admin"), roles[0] if roles else "po")
        out = {
            "id": str(u.id),
            "name": u.name,
            "role": primary,
            "roles": roles,
            "phone": u.phone,
            "wh": sid(u.warehouse_id),
            "joined": u.joined_at is not None,
        }
        if role == "admin" and u.joined_at is None:
            out["invite"] = "pending"  # the code itself is never stored in readable form
        return out

    warehouses = list(
        db.session.execute(
            select(Warehouse)
            .where(Warehouse.organisation_id == org, Warehouse.archived_at.is_(None))
            .order_by(Warehouse.name)
        ).scalars()
    )
    products = list(
        db.session.execute(
            select(Product).where(Product.organisation_id == org, Product.archived_at.is_(None)).order_by(Product.name)
        ).scalars()
    )

    # ---- stock ----
    stock: dict = {}
    if role != "admin":
        q = (
            select(StockLevel)
            .join(Warehouse, Warehouse.id == StockLevel.warehouse_id)
            .where(Warehouse.organisation_id == org)
        )
        if scoped:
            q = q.where(StockLevel.warehouse_id == own_wh)
        for lv in db.session.execute(q).scalars():
            stock.setdefault(str(lv.warehouse_id), {})[str(lv.product_id)] = lv.packs

    # ---- orders ----
    orders_out = []
    if role in ("po", "owner", "manager"):
        from .orders import can_flags, org_users

        q = select(Order).where(
            Order.organisation_id == org,
            or_(
                Order.status.in_(("assigned", "invoiced", "in_transit", "delivered", "review")),
                Order.created_at >= since,
            ),
            Order.status != "cancelled",
        )
        if role == "manager":
            q = q.where(Order.warehouse_id == own_wh)
        orders = list(db.session.execute(q.order_by(Order.created_at)).scalars())
        ids = [o.id for o in orders]
        items: dict = {}
        for i in db.session.execute(
            select(OrderItem).where(OrderItem.order_id.in_(ids)).order_by(OrderItem.product_id)
        ).scalars():
            items.setdefault(i.order_id, []).append(i)
        events: dict = {}
        for e in db.session.execute(
            select(OrderEvent).where(OrderEvent.order_id.in_(ids)).order_by(OrderEvent.id)
        ).scalars():
            events.setdefault(e.order_id, []).append(e)
        org_users()  # warm the cache the rule functions use
        for o in orders:
            its = items.get(o.id, [])
            can = can_flags(o, its)
            review = None
            if o.status == "review" or o.review_by:
                photo = next(
                    (e.file_id for e in reversed(events.get(o.id, [])) if e.file_id and e.type == "mismatch"), None
                )
                review = {
                    "reason": o.review_reason or "",
                    "photo": photo_url(photo),
                    "by": sid(o.review_by),
                    "ts": ms(o.review_at),
                    "decidedBy": sid(o.decided_by),
                    "decider": "owner" if deciders.short_at_handover(its) else "po",
                }
            orders_out.append(
                {
                    "id": o.number,
                    "uuid": str(o.id),
                    "wh": str(o.warehouse_id),
                    "driver": str(o.driver_id),
                    "by": str(o.placed_by),
                    "status": o.status,
                    "created": ms(o.created_at),
                    "eta": ms(o.eta),
                    "manager": sid(o.counter_id),
                    "receivedAt": ms(o.received_at),
                    "note": o.note,
                    "items": [
                        {"p": str(i.product_id), "q": i.qty_ordered, "h": i.qty_handed, "r": i.qty_counted} for i in its
                    ],
                    "events": [
                        {
                            "ts": ms(e.created_at),
                            "by": sid(e.actor_id),
                            "kind": "photo" if e.file_id else ("msg" if e.actor_id else "sys"),
                            "text": e.text,
                            "photo": photo_url(e.file_id),
                        }
                        for e in events.get(o.id, [])
                    ],
                    "review": review,
                    "can": can,
                }
            )

    # ---- drivers ----
    drivers = []
    if role in ("po", "owner", "manager"):
        drivers = [
            {"id": str(d.id), "name": d.name, "phone": d.phone}
            for d in db.session.execute(
                select(Driver).where(Driver.organisation_id == org).order_by(Driver.name)
            ).scalars()
        ]

    # ---- customers and sales ----
    customers, sales_out = [], []
    if role in ("pos", "owner", "po"):
        cq = select(Customer).where(Customer.organisation_id == org)
        sq = select(Sale).where(
            Sale.organisation_id == org,
            or_(Sale.created_at >= since, (Sale.paid_naira < Sale.total_naira) & Sale.voided_at.is_(None)),
        )
        if role == "pos":
            cq, sq = cq.where(Customer.warehouse_id == own_wh), sq.where(Sale.warehouse_id == own_wh)
        if role == "po":
            # A PO decides void requests, so they see only the sales waiting for that decision.
            sq = select(Sale).where(
                Sale.organisation_id == org, Sale.void_requested_at.is_not(None), Sale.voided_at.is_(None)
            )
            cq = cq.where(Customer.id.in_(sq.with_only_columns(Sale.customer_id).scalar_subquery()))
        customers = [
            {"id": str(c.id), "name": c.name, "phone": c.phone or "", "wh": str(c.warehouse_id)}
            for c in db.session.execute(cq.order_by(Customer.name)).scalars()
        ]
        sales = list(db.session.execute(sq.order_by(Sale.created_at)).scalars())
        sids = [x.id for x in sales]
        sitems: dict = {}
        for i in db.session.execute(select(SaleItem).where(SaleItem.sale_id.in_(sids))).scalars():
            sitems.setdefault(i.sale_id, []).append(i)
        pays: dict = {}
        for p in db.session.execute(
            select(SalePayment).where(SalePayment.sale_id.in_(sids)).order_by(SalePayment.created_at)
        ).scalars():
            pays.setdefault(p.sale_id, []).append(p)
        for x in sales:
            ps = pays.get(x.id, [])
            pay = "credit" if x.pay_mode == "later" or not ps else METHOD_TO_APP.get(ps[0].method, "cash")
            sales_out.append(
                {
                    "id": x.number,
                    "uuid": str(x.id),
                    "wh": str(x.warehouse_id),
                    "by": str(x.sold_by),
                    "customer": sid(x.customer_id),
                    "items": [
                        {"p": str(i.product_id), "q": i.qty, "price": i.price_naira} for i in sitems.get(x.id, [])
                    ],
                    "total": x.total_naira,
                    "pay": pay,
                    "paid": x.paid_naira,
                    "payments": [
                        {
                            "amt": p.amount_naira,
                            "method": METHOD_TO_APP.get(p.method, "cash"),
                            "ts": ms(p.created_at),
                            "by": str(p.taken_by),
                        }
                        for p in ps
                    ],
                    "ts": ms(x.created_at),
                    "voided": x.voided_at is not None,
                    "voidRequested": x.void_requested_at is not None and x.voided_at is None,
                    "can": {"decideVoid": deciders.can_decide_void(me, s, x)},
                }
            )

    # ---- stock requests, adjustments, spot checks ----
    stock_reqs, adjustments, spot_checks = [], [], []
    if role in ("po", "owner", "manager"):
        q = select(StockRequest).where(
            StockRequest.organisation_id == org,
            or_(StockRequest.status == "pending", StockRequest.created_at >= since),
        )
        if role == "manager":
            q = q.where(StockRequest.warehouse_id == own_wh)
        reqs = list(db.session.execute(q.order_by(StockRequest.created_at)).scalars())
        lines: dict = {}
        for line in db.session.execute(
            select(StockRequestLine).where(StockRequestLine.request_id.in_([r.id for r in reqs]))
        ).scalars():
            lines.setdefault(line.request_id, []).append(line)
        for r in reqs:
            ls = lines.get(r.id, [])
            if r.kind == "loss":
                app_lines = [{"p": str(x.product_id), "q": -x.delta} for x in ls]
            else:
                app_lines = [
                    {"p": str(x.product_id), "from": x.system_packs, "to": x.system_packs + x.delta} for x in ls
                ]
            stock_reqs.append(
                {
                    "id": r.number,
                    "uuid": str(r.id),
                    "wh": str(r.warehouse_id),
                    "by": str(r.requested_by),
                    "ts": ms(r.created_at),
                    "kind": r.kind,
                    "lines": app_lines,
                    "reason": r.reason,
                    "note": r.note or "",
                    "photo": photo_url(r.file_id),
                    "status": "rejected" if r.status == "cancelled" else r.status,
                    "cancelled": r.status == "cancelled",
                    "decidedBy": sid(r.decided_by),
                    "decidedAt": ms(r.decided_at),
                    "can": {"decide": deciders.can_decide_stock_request(me, s, r)},
                }
            )
    if role in ("po", "owner"):
        moves = db.session.execute(
            select(StockMovement)
            .join(Warehouse, Warehouse.id == StockMovement.warehouse_id)
            .where(
                Warehouse.organisation_id == org,
                StockMovement.kind.in_(("loss", "count_fix", "spot_check")),
                StockMovement.created_at >= since,
            )
            .order_by(StockMovement.id)
        ).scalars()
        adjustments = [
            {
                "wh": str(m.warehouse_id),
                "p": str(m.product_id),
                "q": m.delta,
                "reason": m.reason or m.kind,
                "by": sid(m.requested_by),
                "approvedBy": sid(m.approved_by),
                "ts": ms(m.created_at),
                "photo": None,
            }
            for m in moves
        ]
        checks = list(
            db.session.execute(
                select(SpotCheck)
                .where(SpotCheck.organisation_id == org, SpotCheck.created_at >= since)
                .order_by(SpotCheck.created_at)
            ).scalars()
        )
        clines: dict = {}
        for line in db.session.execute(
            select(SpotCheckLine).where(SpotCheckLine.spot_check_id.in_([c.id for c in checks]))
        ).scalars():
            clines.setdefault(line.spot_check_id, []).append(line)
        spot_checks = [
            {
                "id": str(c.id),
                "wh": str(c.warehouse_id),
                "by": str(c.done_by),
                "ts": ms(c.created_at),
                "lines": [
                    {"p": str(x.product_id), "sys": x.system_packs, "counted": x.counted_packs}
                    for x in clines.get(c.id, [])
                ],
                "applied": c.applied_at is not None,
            }
            for c in checks
        ]

    # ---- expenses ----
    expense_types, expenses_out = [], []
    if role in ("po", "owner", "admin"):
        expense_types = [
            {"id": str(t.id), "name": t.name}
            for t in db.session.execute(
                select(ExpenseType)
                .where(ExpenseType.organisation_id == org, ExpenseType.archived_at.is_(None))
                .order_by(ExpenseType.name)
            ).scalars()
        ]
    if role in ("po", "owner"):
        q = (
            select(ExpenseClaim, Order.number)
            .outerjoin(Order, Order.id == ExpenseClaim.order_id)
            .where(
                ExpenseClaim.organisation_id == org,
                or_(ExpenseClaim.status.in_(("pending", "approved")), ExpenseClaim.created_at >= since),
            )
        )
        if role == "po":
            q = q.where(ExpenseClaim.claimed_by == me.id)
        for c, number in db.session.execute(q.order_by(ExpenseClaim.created_at)).all():
            may = deciders.can_decide_expense(me, s, c)
            expenses_out.append(
                {
                    "id": str(c.id),
                    "type": str(c.type_id),
                    "amount": c.amount_naira,
                    "by": str(c.claimed_by),
                    "ts": ms(c.created_at),
                    "note": c.note or "",
                    "order": number,
                    "status": c.status,
                    "receipt": photo_url(c.file_id),
                    "can": {"decide": may and c.status == "pending", "pay": may and c.status == "approved"},
                }
            )

    # ---- notifications ----
    notes = []
    rows = db.session.execute(
        select(Notification, Order.number, StockRequest.number)
        .outerjoin(Order, Order.id == Notification.order_id)
        .outerjoin(StockRequest, StockRequest.id == Notification.stock_request_id)
        .where(Notification.user_id == me.id)
        .order_by(Notification.created_at.desc())
        .limit(NOTE_LIMIT)
    ).all()
    sale_numbers = dict(
        db.session.execute(
            select(Sale.id, Sale.number).where(Sale.id.in_([n.sale_id for n, _, _ in rows if n.sale_id]))
        ).all()
    )
    for n, order_no, sr_no in rows:
        note = {
            "id": str(n.id),
            "to": str(n.user_id),
            "actor": sid(n.actor_id),
            "kind": n.kind,
            "text": n.text,
            "ts": ms(n.created_at),
            "read": n.read_at is not None,
        }
        if n.done_label:
            note["done"] = n.done_label
        if order_no:
            note["order"] = order_no
        if n.expense_id:
            note["exp"] = str(n.expense_id)
        if sr_no:
            note["sreq"] = sr_no
        if n.sale_id:
            note["sale"] = sale_numbers.get(n.sale_id)
        if n.user_change_id:
            note["req"] = str(n.user_change_id)
        notes.append(note)

    return {
        "v": 17,
        "me": {"id": str(me.id), "activeRole": role, "roles": sorted(me.roles), "wh": sid(me.warehouse_id)},
        "users": [user_out(u) for u in users],
        "drivers": drivers,
        "warehouses": [
            {"id": str(w.id), "name": w.name, "city": w.city, "state": w.state, "address": ""} for w in warehouses
        ],
        "products": [{"id": str(p.id), "name": p.name, "price": p.price_naira} for p in products],
        "customers": customers,
        "requests": [],
        "sales": sales_out,
        "saleSeq": 0,
        "stock": stock,
        "adjustments": adjustments,
        "stockReqs": stock_reqs,
        "spotChecks": spot_checks,
        "expenseTypes": expense_types,
        "orders": orders_out,
        "expenses": expenses_out,
        "notes": notes,
        "seq": 0,
    }
