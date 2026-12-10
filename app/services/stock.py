# app/services/stock.py
"""The ledger: the only code that changes stock.

Every change inserts a stock_movements row and updates stock_levels in the caller's
transaction. Fixes from the audit (H6):
- missing stock_levels rows are created first (INSERT ... ON CONFLICT DO NOTHING),
  so a first delivery of a product to a warehouse doesn't crash;
- rows are always locked in (warehouse_id, product_id) order, so two multi-product
  sales can't deadlock each other;
- deadlocks and lock timeouts are retried by run_in_transaction().
"""

import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError

from ..errors import ApiError
from ..extensions import db
from ..models import Product, StockLevel, StockMovement

log = logging.getLogger(__name__)
RETRYABLE = {"40P01", "40001", "55P03"}  # deadlock, serialization failure, lock not available


@dataclass(frozen=True)
class Movement:
    warehouse_id: uuid.UUID
    product_id: uuid.UUID
    delta: int
    kind: str
    reason: str | None = None
    links: dict = field(default_factory=dict)  # order_id, sale_id, stock_request_id, spot_check_id
    requested_by: uuid.UUID | None = None
    approved_by: uuid.UUID | None = None
    at: datetime | None = None  # when it really happened (offline work); default: now

    @property
    def key(self) -> tuple[uuid.UUID, uuid.UUID]:
        return (self.warehouse_id, self.product_id)


def move_stock(movements: list[Movement]) -> dict[tuple, int]:
    """Apply movements inside the current transaction. Returns the new balances.

    Raises INSUFFICIENT_STOCK (and changes nothing) if any balance would go below zero.
    The caller commits; if anything later fails, everything rolls back together.
    """
    if not movements:
        return {}
    for m in movements:
        if not isinstance(m.delta, int) or isinstance(m.delta, bool) or m.delta == 0:
            raise ValueError("delta must be a non-zero whole number of packs")

    keys = sorted({m.key for m in movements}, key=lambda k: (str(k[0]), str(k[1])))
    db.session.execute(
        insert(StockLevel)
        .values([{"warehouse_id": w, "product_id": p, "packs": 0} for w, p in keys])
        .on_conflict_do_nothing(index_elements=["warehouse_id", "product_id"])
    )
    levels = {
        (lv.warehouse_id, lv.product_id): lv
        for lv in db.session.execute(
            select(StockLevel)
            .where(tuple_(StockLevel.warehouse_id, StockLevel.product_id).in_(keys))
            .order_by(StockLevel.warehouse_id, StockLevel.product_id)
            .with_for_update()
        ).scalars()
    }

    projected = {k: levels[k].packs for k in keys}
    for m in movements:
        projected[m.key] += m.delta
    short = [k for k in keys if projected[k] < 0]
    if short:
        w, p = short[0]
        name = db.session.get(Product, p).name
        available = levels[(w, p)].packs
        raise ApiError(
            409,
            "INSUFFICIENT_STOCK",
            f"Only {available} packs of {name} left.",
            {"productId": str(p), "warehouseId": str(w), "available": available},
        )

    for k in keys:
        levels[k].packs = projected[k]
        levels[k].updated_at = func.now()
    db.session.add_all(
        StockMovement(
            warehouse_id=m.warehouse_id,
            product_id=m.product_id,
            delta=m.delta,
            kind=m.kind,
            reason=m.reason,
            requested_by=m.requested_by,
            approved_by=m.approved_by,
            **({"created_at": m.at} if m.at is not None else {}),
            **m.links,
        )
        for m in movements
    )
    db.session.flush()
    return projected


def levels_at(warehouse_id, product_ids, at: datetime | None) -> dict:
    """Packs per product as they stood at `at` (now if None): today's balance minus later movements.

    Offline sales are stored at the time they really happened, so they are counted correctly too.
    """
    product_ids = list(product_ids)
    found = dict(
        db.session.execute(
            select(StockLevel.product_id, StockLevel.packs).where(
                StockLevel.warehouse_id == warehouse_id, StockLevel.product_id.in_(product_ids)
            )
        ).all()
    )
    if at is not None:
        later = dict(
            db.session.execute(
                select(StockMovement.product_id, func.sum(StockMovement.delta))
                .where(
                    StockMovement.warehouse_id == warehouse_id,
                    StockMovement.product_id.in_(product_ids),
                    StockMovement.created_at > at,
                )
                .group_by(StockMovement.product_id)
            ).all()
        )
        return {p: found.get(p, 0) - int(later.get(p, 0)) for p in product_ids}
    return {p: found.get(p, 0) for p in product_ids}


def cover_shortfalls(warehouse_id, wanted: dict, sale_id, requested_by, at: datetime | None) -> dict:
    """For an offline sale: if the system has fewer packs than were sold, record the gap first.

    The gap is a 'shortfall' movement (+packs, linked to the sale), so the sale itself can then
    be applied in full and stock never goes below zero. Returns {product_id: packs short}.
    Call inside the sale's transaction, before the sale's own movements.
    """
    keys = sorted(wanted, key=str)
    db.session.execute(
        insert(StockLevel)
        .values([{"warehouse_id": warehouse_id, "product_id": p, "packs": 0} for p in keys])
        .on_conflict_do_nothing(index_elements=["warehouse_id", "product_id"])
    )
    have = dict(
        db.session.execute(
            select(StockLevel.product_id, StockLevel.packs)
            .where(StockLevel.warehouse_id == warehouse_id, StockLevel.product_id.in_(keys))
            .order_by(StockLevel.product_id)
            .with_for_update()
        ).all()
    )
    short = {p: wanted[p] - have.get(p, 0) for p in keys if wanted[p] > have.get(p, 0)}
    move_stock(
        [
            Movement(
                warehouse_id,
                p,
                n,
                "shortfall",
                reason="Sold offline with no stock on record",
                links={"sale_id": sale_id},
                requested_by=requested_by,
                at=at,
            )
            for p, n in short.items()
        ]
    )
    return short


def run_in_transaction[T](fn: Callable[[], T], retries: int = 2) -> T:
    """Run fn and commit; retry on deadlock or lock timeout; roll back on any error."""
    for attempt in range(retries + 1):
        try:
            result = fn()
            db.session.commit()
            return result
        except OperationalError as e:
            db.session.rollback()
            if getattr(e.orig, "sqlstate", None) in RETRYABLE and attempt < retries:
                log.warning("stock_retry", extra={"attempt": attempt + 1})
                time.sleep(0.05 * (attempt + 1))
                continue
            raise
        except Exception:
            db.session.rollback()
            raise
    raise AssertionError("unreachable")


def ledger_differences() -> list[dict]:
    """Rows where SUM(delta) != stock_levels.packs. Run in one snapshot (audit L10)."""
    sums = (
        select(StockMovement.warehouse_id, StockMovement.product_id, func.sum(StockMovement.delta).label("total"))
        .group_by(StockMovement.warehouse_id, StockMovement.product_id)
        .subquery()
    )
    rows = db.session.execute(
        select(
            func.coalesce(StockLevel.warehouse_id, sums.c.warehouse_id),
            func.coalesce(StockLevel.product_id, sums.c.product_id),
            func.coalesce(StockLevel.packs, 0),
            func.coalesce(sums.c.total, 0),
        )
        .select_from(StockLevel)
        .join(
            sums,
            (sums.c.warehouse_id == StockLevel.warehouse_id) & (sums.c.product_id == StockLevel.product_id),
            full=True,
        )
        .where(func.coalesce(StockLevel.packs, 0) != func.coalesce(sums.c.total, 0))
    ).all()
    return [{"warehouseId": str(w), "productId": str(p), "balance": b, "ledger": int(t)} for w, p, b, t in rows]
