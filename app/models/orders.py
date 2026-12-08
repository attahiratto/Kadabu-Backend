# app/models/orders.py
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, Sequence, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db
from ._types import fk, now_col, order_status_enum, org_fk, ts, uuid_pk

order_number_seq = Sequence("order_number_seq", metadata=db.metadata)


class Order(db.Model):
    __tablename__ = "orders"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    number: Mapped[str] = mapped_column(Text, nullable=False)
    warehouse_id: Mapped[uuid.UUID] = fk("warehouses.id", nullable=False)
    driver_id: Mapped[uuid.UUID] = fk("drivers.id", nullable=False)
    placed_by: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    counter_id: Mapped[uuid.UUID | None] = fk("users.id")
    # Who recorded the driver's handover counts; may differ from placed_by if the placer was removed.
    handover_by: Mapped[uuid.UUID | None] = fk("users.id")
    status: Mapped[str] = mapped_column(order_status_enum, nullable=False, server_default="assigned")
    note: Mapped[str | None] = mapped_column(Text)
    eta: Mapped[datetime | None] = ts()
    invoiced_at: Mapped[datetime | None] = ts()
    departed_at: Mapped[datetime | None] = ts()
    arrived_at: Mapped[datetime | None] = ts()
    counted_at: Mapped[datetime | None] = ts()
    received_at: Mapped[datetime | None] = ts()
    cancelled_at: Mapped[datetime | None] = ts()
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    review_reason: Mapped[str | None] = mapped_column(Text)
    review_note: Mapped[str | None] = mapped_column(Text)
    review_by: Mapped[uuid.UUID | None] = fk("users.id")
    review_at: Mapped[datetime | None] = ts()
    decided_by: Mapped[uuid.UUID | None] = fk("users.id")
    decided_at: Mapped[datetime | None] = ts()
    decision: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        UniqueConstraint("organisation_id", "number", name="orders_org_number"),
        CheckConstraint("decision IN ('accepted','recount')", name="orders_decision"),
        # The counter can never be the person who placed the order (audit C2).
        CheckConstraint("counter_id IS NULL OR counter_id <> placed_by", name="orders_counter_not_placer"),
        CheckConstraint(
            "counter_id IS NULL OR handover_by IS NULL OR counter_id <> handover_by",
            name="orders_counter_not_handover",
        ),
        Index("orders_warehouse_status", "warehouse_id", "status"),
        Index("orders_placed_by_status", "placed_by", "status"),
        Index("orders_counter_status", "counter_id", "status"),
    )


class OrderItem(db.Model):
    __tablename__ = "order_items"
    order_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("orders.id"), primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("products.id"), primary_key=True)
    qty_ordered: Mapped[int] = mapped_column(Integer, nullable=False)
    qty_handed: Mapped[int | None] = mapped_column(Integer)
    qty_counted: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (
        CheckConstraint("qty_ordered > 0", name="oi_ordered_pos"),
        CheckConstraint("qty_handed >= 0 AND qty_handed <= qty_ordered", name="oi_handed_range"),  # audit L3
        CheckConstraint("qty_counted >= 0 AND qty_counted <= qty_handed", name="oi_counted_range"),
    )


class OrderEvent(db.Model):  # append-only
    __tablename__ = "order_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_id: Mapped[uuid.UUID] = fk("orders.id", nullable=False)
    actor_id: Mapped[uuid.UUID | None] = fk("users.id")
    type: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    file_id: Mapped[uuid.UUID | None] = fk("files.id")
    data: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (Index("order_events_order", "order_id", "created_at"),)
