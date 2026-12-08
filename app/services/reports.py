# app/services/reports.py
"""Owner reports. Stock differences: losses and count fixes per warehouse and per person who asked.

Delivery shortages are not included; they belong to their orders.
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from flask import current_app, g
from sqlalchemy import case, func, select

from ..auth.sessions import now
from ..extensions import db
from ..models import StockMovement, User, Warehouse


def since_local_midnight(days: int) -> datetime:
    """Start of the day `days - 1` days ago, in the display time zone (Africa/Lagos)."""
    tz = ZoneInfo(current_app.config.get("DISPLAY_TZ", "Africa/Lagos"))
    today = now().astimezone(tz).date()
    return datetime.combine(today - timedelta(days=days - 1), time.min, tzinfo=tz)


def stock_differences(days: int) -> dict:
    start = since_local_midnight(days)
    lost = func.coalesce(func.sum(case((StockMovement.kind == "loss", -StockMovement.delta), else_=0)), 0)
    fixed = func.coalesce(
        func.sum(case((StockMovement.kind.in_(("count_fix", "spot_check")), StockMovement.delta), else_=0)), 0
    )
    rows = db.session.execute(
        select(Warehouse.id, Warehouse.name, User.id, User.name, lost.label("lost"), fixed.label("fixed"))
        .select_from(StockMovement)
        .join(Warehouse, Warehouse.id == StockMovement.warehouse_id)
        .outerjoin(User, User.id == StockMovement.requested_by)
        .where(
            Warehouse.organisation_id == g.user.organisation_id,
            StockMovement.kind.in_(("loss", "count_fix", "spot_check")),
            StockMovement.created_at >= start,
        )
        .group_by(Warehouse.id, Warehouse.name, User.id, User.name)
        .order_by(Warehouse.name, User.name)
    ).all()
    warehouses: dict = {}
    for wh_id, wh_name, u_id, u_name, lost_n, fixed_n in rows:
        w = warehouses.setdefault(
            wh_id, {"id": str(wh_id), "name": wh_name, "packsLost": 0, "netCountFix": 0, "byPerson": []}
        )
        w["packsLost"] += int(lost_n)
        w["netCountFix"] += int(fixed_n)
        w["byPerson"].append(
            {
                "person": {"id": str(u_id), "name": u_name} if u_id else None,
                "packsLost": int(lost_n),
                "netCountFix": int(fixed_n),
            }
        )
    return {"days": days, "from": start.isoformat(), "warehouses": list(warehouses.values())}


MOVING = ("assigned", "invoiced", "in_transit", "delivered", "review")


def week_start() -> datetime:
    """Monday 00:00 of this week in the display time zone."""
    tz = ZoneInfo(current_app.config.get("DISPLAY_TZ", "Africa/Lagos"))
    today = now().astimezone(tz).date()
    return datetime.combine(today - timedelta(days=today.weekday()), time.min, tzinfo=tz)


def overview() -> dict:
    """The Owner's home screen in one call."""
    from ..models import ExpenseClaim, Order, Product, StockLevel
    from .sales import sales_today

    org = g.user.organisation_id
    since = week_start()
    received = db.session.execute(
        select(func.coalesce(func.sum(StockMovement.delta), 0))
        .join(Warehouse, Warehouse.id == StockMovement.warehouse_id)
        .where(
            Warehouse.organisation_id == org,
            StockMovement.kind == "delivery",
            StockMovement.created_at >= since,
        )
    ).scalar_one()
    stock_rows = db.session.execute(
        select(Warehouse.id, Warehouse.name, Product.name, StockLevel.packs, Product.price_naira)
        .join(StockLevel, StockLevel.warehouse_id == Warehouse.id)
        .join(Product, Product.id == StockLevel.product_id)
        .where(Warehouse.organisation_id == org, Warehouse.archived_at.is_(None))
        .order_by(Warehouse.name, Product.name)
    ).all()
    stock: dict = {}
    for wid, wname, pname, packs, price in stock_rows:
        w = stock.setdefault(wid, {"id": str(wid), "name": wname, "packs": 0, "valueNaira": 0, "items": []})
        w["packs"] += packs
        w["valueNaira"] += packs * price
        w["items"].append({"product": pname, "packs": packs})
    moving = dict(
        db.session.execute(
            select(Order.status, func.count())
            .where(
                Order.organisation_id == org,
                Order.status.in_(("assigned", "invoiced", "in_transit", "delivered", "review")),
            )
            .group_by(Order.status)
        ).all()
    )
    claims = dict(
        (s, (int(n), int(t)))
        for s, n, t in db.session.execute(
            select(ExpenseClaim.status, func.count(), func.coalesce(func.sum(ExpenseClaim.amount_naira), 0))
            .where(ExpenseClaim.organisation_id == org, ExpenseClaim.status.in_(("pending", "approved")))
            .group_by(ExpenseClaim.status)
        ).all()
    )
    today = sales_today()
    return {
        "packsReceivedThisWeek": int(received),
        "weekStart": since.date().isoformat(),
        "stock": list(stock.values()),
        "salesToday": today["totals"],
        "ordersMoving": {s: moving.get(s, 0) for s in ("assigned", "invoiced", "in_transit", "delivered", "review")},
        "claimsWaiting": {
            "toDecide": {"count": claims.get("pending", (0, 0))[0], "totalNaira": claims.get("pending", (0, 0))[1]},
            "toPay": {"count": claims.get("approved", (0, 0))[0], "totalNaira": claims.get("approved", (0, 0))[1]},
        },
    }


def sales_report(from_, to) -> dict:
    """Totals per warehouse and per product for sales in the range (voided sales listed apart)."""
    from ..models import Product, Sale, SaleItem, SalePayment

    org = g.user.organisation_id
    if from_ is None:
        from_ = since_local_midnight(30)
    to = to or now()
    live = [Sale.organisation_id == org, Sale.created_at >= from_, Sale.created_at < to]
    per_wh = db.session.execute(
        select(
            Warehouse.name,
            func.count(Sale.id),
            func.coalesce(func.sum(Sale.total_naira), 0),
            func.coalesce(func.sum(Sale.total_naira - Sale.paid_naira), 0),
        )
        .join(Warehouse, Warehouse.id == Sale.warehouse_id)
        .where(*live, Sale.voided_at.is_(None))
        .group_by(Warehouse.name)
        .order_by(Warehouse.name)
    ).all()
    collected = dict(
        db.session.execute(
            select(Warehouse.name, func.sum(SalePayment.amount_naira))
            .join(Sale, Sale.id == SalePayment.sale_id)
            .join(Warehouse, Warehouse.id == Sale.warehouse_id)
            .where(
                Sale.organisation_id == org,
                SalePayment.created_at >= from_,
                SalePayment.created_at < to,
                Sale.voided_at.is_(None),
            )
            .group_by(Warehouse.name)
        ).all()
    )
    per_product = db.session.execute(
        select(Product.name, func.sum(SaleItem.qty), func.sum(SaleItem.qty * SaleItem.price_naira))
        .join(Sale, Sale.id == SaleItem.sale_id)
        .join(Product, Product.id == SaleItem.product_id)
        .where(*live, Sale.voided_at.is_(None))
        .group_by(Product.name)
        .order_by(Product.name)
    ).all()
    voided = db.session.execute(
        select(func.count(), func.coalesce(func.sum(Sale.total_naira), 0)).where(*live, Sale.voided_at.is_not(None))
    ).one()
    rows = [
        {"warehouse": w, "sales": n, "sold": int(t), "owed": int(o), "collected": int(collected.get(w) or 0)}
        for w, n, t, o in per_wh
    ]
    return {
        "from": from_.isoformat(),
        "to": to.isoformat(),
        "warehouses": rows,
        "products": [{"product": p, "packs": int(q), "sold": int(t)} for p, q, t in per_product],
        "totals": {k: sum(r[k] for r in rows) for k in ("sales", "sold", "owed", "collected")},
        "voided": {"sales": voided[0], "totalNaira": int(voided[1])},
    }
