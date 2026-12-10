# app/services/spot_checks.py
"""Spot checks: a PO who doesn't manage the warehouse counts every product there.

Applying adds the difference found at check time (counted - system_packs) to the current
stock. It never sets stock to the counted figure, so sales made after the count stay counted.
A check applies once and only within 24 hours (confirmed rule).
"""

import uuid
from datetime import timedelta

from flask import g
from sqlalchemy import or_, select, update

from ..auth.middleware import current_role
from ..auth.sessions import now
from ..errors import ApiError
from ..extensions import db
from ..models import Product, SpotCheck, SpotCheckLine, StockLevel, User, Warehouse
from ..rules import deciders
from ..rules.deciders import SessionLike
from .audit import audit
from .notifications import notify
from .paging import next_cursor, paged
from .stock import Movement, levels_at, move_stock
from .stock_requests import cancel_superseded

APPLY_WITHIN = timedelta(hours=24)


def session_like() -> SessionLike:
    return SessionLike(active_role=current_role())


def require_checker(warehouse_id) -> None:
    if not deciders.can_spot_check(g.user, session_like(), warehouse_id):
        raise ApiError(403, "NOT_YOUR_DECISION", "Spot checks are done by a PO who doesn't manage this warehouse.")


def products_to_count(warehouse_id) -> dict:
    """Every active product, and every archived product that still has stock here: product_id -> system packs."""
    rows = db.session.execute(
        select(Product.id, StockLevel.packs)
        .outerjoin(StockLevel, (StockLevel.product_id == Product.id) & (StockLevel.warehouse_id == warehouse_id))
        .where(
            Product.organisation_id == g.user.organisation_id,
            or_(Product.archived_at.is_(None), StockLevel.packs > 0),
        )
    ).all()
    return {p: packs or 0 for p, packs in rows}


def lines_of(check: SpotCheck) -> list[SpotCheckLine]:
    return list(
        db.session.execute(
            select(SpotCheckLine).where(SpotCheckLine.spot_check_id == check.id).order_by(SpotCheckLine.product_id)
        ).scalars()
    )


def load_check(check_id: uuid.UUID, lock: bool = False) -> SpotCheck:
    q = select(SpotCheck).where(SpotCheck.id == check_id, SpotCheck.organisation_id == g.user.organisation_id)
    if lock:
        q = q.with_for_update()
    check = db.session.execute(q).scalar_one_or_none()
    if check is None:
        raise ApiError(404, "NOT_FOUND", "Spot check not found.")
    return check


def start(warehouse_id, lines, at=None) -> SpotCheck:
    """at: when the count was really done (offline). System figures and the 24 hours start then."""
    wh = db.session.get(Warehouse, warehouse_id)
    if wh is None or wh.archived_at is not None or wh.organisation_id != g.user.organisation_id:
        raise ApiError(400, "VALIDATION", "Choose an active warehouse.")
    require_checker(wh.id)
    counted = {line.productId: line.counted for line in lines}
    if len(counted) != len(lines):
        raise ApiError(400, "VALIDATION", "Each product can appear only once.")
    system = products_to_count(wh.id)
    if at is not None:
        system = levels_at(wh.id, system, at)
    if set(counted) != set(system):
        missing = [str(p) for p in set(system) - set(counted)]
        raise ApiError(
            400,
            "VALIDATION",
            "Count every product in the warehouse, including old products that still have stock.",
            {"missing": missing, "unexpected": [str(p) for p in set(counted) - set(system)]},
        )
    check = SpotCheck(warehouse_id=wh.id, done_by=g.user.id)
    if at is not None:
        check.created_at = at
    db.session.add(check)
    db.session.flush()
    db.session.add_all(
        SpotCheckLine(spot_check_id=check.id, product_id=p, system_packs=system[p], counted_packs=c)
        for p, c in counted.items()
    )
    diffs = sum(1 for p, c in counted.items() if c != system[p])
    audit("spot_check.start", "spot_check", check.id, {"warehouse_id": str(wh.id), "differences": diffs})
    db.session.commit()
    return check


def apply(check_id: uuid.UUID, at=None) -> SpotCheck:
    """at: when the PO pressed apply (offline). It counts if that was within the 24 hours."""
    check = load_check(check_id, lock=True)
    require_checker(check.warehouse_id)
    if check.applied_at is not None:
        raise ApiError(409, "STALE_STATE", "This spot check has already been applied.")
    if (at or now()) - check.created_at > APPLY_WITHIN:
        raise ApiError(409, "STALE_STATE", "This spot check is more than 24 hours old. Do a new one.")
    lines = lines_of(check)
    diffs = [x for x in lines if x.counted_packs != x.system_packs]
    t = now()
    # Guard so it applies once even without the row lock.
    done = db.session.execute(
        update(SpotCheck).where(SpotCheck.id == check.id, SpotCheck.applied_at.is_(None)).values(applied_at=t)
    )
    if done.rowcount != 1:
        raise ApiError(409, "STALE_STATE", "This spot check has already been applied.")
    move_stock(
        [
            Movement(
                check.warehouse_id,
                x.product_id,
                x.counted_packs - x.system_packs,
                "spot_check",
                reason="Spot check",
                links={"spot_check_id": check.id},
                requested_by=check.done_by,
                approved_by=g.user.id,
            )
            for x in diffs
        ]
    )
    cancel_superseded(check.warehouse_id, [x.product_id for x in lines])
    wh = db.session.get(Warehouse, check.warehouse_id)
    if diffs:
        names = dict(
            db.session.execute(
                select(Product.id, Product.name).where(Product.id.in_([x.product_id for x in diffs]))
            ).all()
        )
        changes = ", ".join(f"{names[x.product_id]} {x.counted_packs - x.system_packs:+d}" for x in diffs)
        text_ = f"{g.user.name} applied a spot check at {wh.name}. Stock corrected: {changes}."
    else:
        text_ = f"{g.user.name} applied a spot check at {wh.name}. Everything matched."
    managers = db.session.execute(
        select(User).where(
            User.organisation_id == g.user.organisation_id,
            User.warehouse_id == check.warehouse_id,
            User.removed_at.is_(None),
        )
    ).scalars()
    notify([u for u in managers if u.has_role("manager")], "stock", text_)
    audit("spot_check.apply", "spot_check", check.id, {"differences": len(diffs)})
    db.session.commit()
    db.session.refresh(check)
    return check


# ---------- reading ----------


def check_out(check: SpotCheck) -> dict:
    lines = lines_of(check)
    names = dict(
        db.session.execute(select(Product.id, Product.name).where(Product.id.in_([x.product_id for x in lines]))).all()
    )
    wh = db.session.get(Warehouse, check.warehouse_id)
    who = db.session.get(User, check.done_by)
    fresh = check.applied_at is None and now() - check.created_at <= APPLY_WITHIN
    return {
        "id": str(check.id),
        "warehouse": {"id": str(wh.id), "name": wh.name},
        "doneBy": {"id": str(who.id), "name": who.name},
        "createdAt": check.created_at.isoformat(),
        "appliedAt": check.applied_at.isoformat() if check.applied_at else None,
        "lines": [
            {
                "productId": str(x.product_id),
                "product": names.get(x.product_id),
                "systemPacks": x.system_packs,
                "countedPacks": x.counted_packs,
                "difference": x.counted_packs - x.system_packs,
            }
            for x in lines
        ],
        "differences": sum(1 for x in lines if x.counted_packs != x.system_packs),
        "can": {"apply": fresh and deciders.can_spot_check(g.user, session_like(), check.warehouse_id)},
    }


def list_checks(warehouse_id, limit: int, cursor) -> dict:
    q = select(SpotCheck).where(SpotCheck.organisation_id == g.user.organisation_id)
    if warehouse_id:
        q = q.where(SpotCheck.warehouse_id == warehouse_id)
    rows = list(db.session.execute(paged(q, SpotCheck, cursor).limit(limit + 1)).scalars())
    more = len(rows) > limit
    rows = rows[:limit]
    return {"items": [check_out(c) for c in rows], "nextCursor": next_cursor(rows[-1]) if more and rows else None}
