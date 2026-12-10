# app/models/stock.py
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, Sequence, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db
from ._types import fk, movement_kind_enum, now_col, org_fk, ts, uuid_pk

stock_request_number_seq = Sequence("stock_request_number_seq", metadata=db.metadata)


class StockLevel(db.Model):
    """Cached balance, updated in the same transaction as each movement."""

    __tablename__ = "stock_levels"
    warehouse_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("warehouses.id"), primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("products.id"), primary_key=True)
    packs: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    updated_at: Mapped[datetime] = now_col()
    __table_args__ = (CheckConstraint("packs >= 0", name="stock_levels_nonneg"),)


class StockMovement(db.Model):  # append-only ledger
    __tablename__ = "stock_movements"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    warehouse_id: Mapped[uuid.UUID] = fk("warehouses.id", nullable=False)
    product_id: Mapped[uuid.UUID] = fk("products.id", nullable=False)
    delta: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(movement_kind_enum, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    order_id: Mapped[uuid.UUID | None] = fk("orders.id")
    sale_id: Mapped[uuid.UUID | None] = fk("sales.id")
    stock_request_id: Mapped[uuid.UUID | None] = fk("stock_requests.id")
    spot_check_id: Mapped[uuid.UUID | None] = fk("spot_checks.id")
    requested_by: Mapped[uuid.UUID | None] = fk("users.id")
    approved_by: Mapped[uuid.UUID | None] = fk("users.id")
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        CheckConstraint("delta <> 0", name="sm_delta_nonzero"),
        # Each kind must carry its link and sign (audit L2).
        CheckConstraint(
            "(kind = 'delivery'   AND order_id IS NOT NULL AND delta > 0) OR "
            "(kind = 'sale'       AND sale_id IS NOT NULL AND delta < 0) OR "
            "(kind = 'sale_void'  AND sale_id IS NOT NULL AND delta > 0) OR "
            "(kind = 'loss'       AND stock_request_id IS NOT NULL AND delta < 0) OR "
            "(kind = 'count_fix'  AND stock_request_id IS NOT NULL) OR "
            "(kind = 'spot_check' AND spot_check_id IS NOT NULL) OR "
            "(kind = 'opening'    AND delta > 0) OR "
            # Packs an offline sale took that the system didn't know it had (migration 0005).
            "(kind = 'shortfall'  AND sale_id IS NOT NULL AND delta > 0)",
            name="sm_kind_links",
        ),
        Index("sm_wh_product_time", "warehouse_id", "product_id", "created_at"),
        # An order's packs can only be received once (audit L1).
        Index(
            "sm_one_delivery_per_order_product",
            "order_id",
            "product_id",
            unique=True,
            postgresql_where=text("kind = 'delivery'"),
        ),
        Index(
            "sm_one_sale_row_per_product",
            "sale_id",
            "product_id",
            "kind",
            unique=True,
            postgresql_where=text("kind IN ('sale','sale_void')"),
        ),
        Index(
            "sm_one_opening_per_wh_product",
            "warehouse_id",
            "product_id",
            unique=True,
            postgresql_where=text("kind = 'opening'"),
        ),
    )


class StockRequest(db.Model):
    __tablename__ = "stock_requests"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    number: Mapped[str] = mapped_column(Text, nullable=False)
    warehouse_id: Mapped[uuid.UUID] = fk("warehouses.id", nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    file_id: Mapped[uuid.UUID | None] = fk("files.id")
    requested_by: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    decided_by: Mapped[uuid.UUID | None] = fk("users.id")
    decided_at: Mapped[datetime | None] = ts()
    decision_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        UniqueConstraint("organisation_id", "number", name="sr_org_number"),
        CheckConstraint("kind IN ('loss','count')", name="sr_kind"),
        # 'cancelled' = superseded by a later correction to the same stock (audit M2).
        CheckConstraint("status IN ('pending','approved','rejected','cancelled')", name="sr_status"),
        CheckConstraint("decided_by IS NULL OR decided_by <> requested_by", name="sr_not_own_decision"),
        Index("sr_status", "status"),
    )


class StockRequestLine(db.Model):
    __tablename__ = "stock_request_lines"
    request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("stock_requests.id"), primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("products.id"), primary_key=True)
    system_packs: Mapped[int] = mapped_column(Integer, nullable=False)
    delta: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (CheckConstraint("delta <> 0", name="srl_delta_nonzero"),)


class SpotCheck(db.Model):
    __tablename__ = "spot_checks"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    warehouse_id: Mapped[uuid.UUID] = fk("warehouses.id", nullable=False)
    done_by: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    applied_at: Mapped[datetime | None] = ts()
    created_at: Mapped[datetime] = now_col()


class SpotCheckLine(db.Model):
    __tablename__ = "spot_check_lines"
    spot_check_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("spot_checks.id"), primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("products.id"), primary_key=True)
    system_packs: Mapped[int] = mapped_column(Integer, nullable=False)
    counted_packs: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (CheckConstraint("counted_packs >= 0", name="scl_counted_nonneg"),)
