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
