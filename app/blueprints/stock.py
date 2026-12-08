# app/blueprints/stock.py
import uuid
from datetime import datetime

from flask import Blueprint, g, jsonify, request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, select
from sqlalchemy.orm import aliased

from ..auth.middleware import current_role, requires
from ..errors import ApiError
from ..extensions import db
from ..models import Product, StockLevel, StockMovement, User, Warehouse
from ..rules.permissions import WAREHOUSE_SCOPED

bp = Blueprint("stock", __name__)


class StockQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse_id: uuid.UUID | None = None


class MovementsQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse_id: uuid.UUID | None = None
    product_id: uuid.UUID | None = None
    from_: datetime | None = Field(default=None, alias="from")
    to: datetime | None = None
    cursor: int | None = Field(default=None, ge=1)
    limit: int = Field(default=30, ge=1, le=100)


def scoped_warehouse(requested: uuid.UUID | None) -> uuid.UUID | None:
    """Managers and POS only ever see their own warehouse; another one is 'not found'."""
    if current_role() in WAREHOUSE_SCOPED:
        own = g.user.warehouse_id
        if own is None or (requested is not None and requested != own):
            raise ApiError(404, "NOT_FOUND", "Warehouse not found.")
        return own
    return requested


@bp.get("/stock")
@requires("stock.read")
def stock_levels():
    q = StockQuery.model_validate(request.args.to_dict())
    wh_id = scoped_warehouse(q.warehouse_id)
    whs = select(Warehouse).where(Warehouse.organisation_id == g.user.organisation_id, Warehouse.archived_at.is_(None))
    if wh_id is not None:
        whs = whs.where(Warehouse.id == wh_id)
    warehouses = db.session.execute(whs.order_by(Warehouse.name)).scalars().all()
    if wh_id is not None and not warehouses:
        raise ApiError(404, "NOT_FOUND", "Warehouse not found.")
    rows = db.session.execute(
        select(Warehouse.id, Product.id, Product.name, Product.price_naira, StockLevel.packs)
        .select_from(Warehouse)
        .join(Product, and_(Product.archived_at.is_(None), Product.organisation_id == Warehouse.organisation_id))
        .outerjoin(StockLevel, and_(StockLevel.warehouse_id == Warehouse.id, StockLevel.product_id == Product.id))
        .where(Warehouse.id.in_([w.id for w in warehouses]))
        .order_by(Product.name)
    ).all()
    by_wh = {w.id: {"id": str(w.id), "name": w.name, "items": []} for w in warehouses}
    for w_id, p_id, name, price, packs in rows:
        by_wh[w_id]["items"].append({"productId": str(p_id), "name": name, "priceNaira": price, "packs": packs or 0})
    return jsonify({"warehouses": list(by_wh.values())})


@bp.get("/stock/movements")
@requires("stock.ledger")
def stock_movements():
    q = MovementsQuery.model_validate(request.args.to_dict())
    asker, approver = aliased(User), aliased(User)
    stmt = (
        select(StockMovement, Product.name, asker.name, approver.name)
        .join(Product, Product.id == StockMovement.product_id)
        .outerjoin(asker, asker.id == StockMovement.requested_by)
        .outerjoin(approver, approver.id == StockMovement.approved_by)
    )
    stmt = stmt.join(Warehouse, Warehouse.id == StockMovement.warehouse_id).where(
        Warehouse.organisation_id == g.user.organisation_id
    )
    if q.warehouse_id:
        stmt = stmt.where(StockMovement.warehouse_id == q.warehouse_id)
    if q.product_id:
        stmt = stmt.where(StockMovement.product_id == q.product_id)
    if q.from_:
        stmt = stmt.where(StockMovement.created_at >= q.from_)
    if q.to:
        stmt = stmt.where(StockMovement.created_at < q.to)
    if q.cursor:
        stmt = stmt.where(StockMovement.id < q.cursor)  # id is monotonic: stable newest-first paging (audit L5)
    rows = db.session.execute(stmt.order_by(StockMovement.id.desc()).limit(q.limit + 1)).all()
    more = len(rows) > q.limit
    rows = rows[: q.limit]
    items = [
        {
            "id": m.id,
            "at": m.created_at.isoformat(),
            "warehouseId": str(m.warehouse_id),
            "productId": str(m.product_id),
            "product": pname,
            "delta": m.delta,
            "kind": m.kind,
            "reason": m.reason,
            "requestedBy": a,
            "approvedBy": b,
            "orderId": str(m.order_id) if m.order_id else None,
            "saleId": str(m.sale_id) if m.sale_id else None,
            "stockRequestId": str(m.stock_request_id) if m.stock_request_id else None,
            "spotCheckId": str(m.spot_check_id) if m.spot_check_id else None,
        }
        for m, pname, a, b in rows
    ]
    return jsonify({"items": items, "nextCursor": str(rows[-1][0].id) if more else None})
