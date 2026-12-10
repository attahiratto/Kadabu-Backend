# app/models/sales.py
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, Sequence, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db
from ._types import fk, now_col, org_fk, ts, uuid_pk

sale_number_seq = Sequence("sale_number_seq", start=1001, metadata=db.metadata)


class Customer(db.Model):
    __tablename__ = "customers"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    phone: Mapped[str | None] = mapped_column(Text)
    warehouse_id: Mapped[uuid.UUID] = fk("warehouses.id", nullable=False)
    created_by: Mapped[uuid.UUID | None] = fk("users.id")
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        Index(
            "customers_wh_phone", "warehouse_id", "phone", unique=True, postgresql_where=text("phone IS NOT NULL")
        ),  # audit L9
        Index("customers_wh_name", "warehouse_id", "name"),
    )


class Sale(db.Model):
    __tablename__ = "sales"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    number: Mapped[str] = mapped_column(Text, nullable=False)
    warehouse_id: Mapped[uuid.UUID] = fk("warehouses.id", nullable=False)
    sold_by: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    customer_id: Mapped[uuid.UUID | None] = fk("customers.id")
    total_naira: Mapped[int] = mapped_column(BigInteger, nullable=False)
    paid_naira: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    pay_mode: Mapped[str] = mapped_column(Text, nullable=False)
    voided_at: Mapped[datetime | None] = ts()
    voided_by: Mapped[uuid.UUID | None] = fk("users.id")
    void_reason: Mapped[str | None] = mapped_column(Text)
    # A POS Manager asks to void; a PO approves (migration 0003).
    void_requested_by: Mapped[uuid.UUID | None] = fk("users.id")
    void_requested_at: Mapped[datetime | None] = ts()
    void_request_reason: Mapped[str | None] = mapped_column(Text)
    void_note: Mapped[str | None] = mapped_column(Text)  # refund given in person, recorded by the PO
    # Set when the sale was recorded offline and synced later; created_at is then the phone's time.
    synced_at: Mapped[datetime | None] = ts()
    # Idempotency key, unique per user, plus a hash of the request so a reused key
    # with a different body is refused instead of returning someone's sale (audit H8).
    client_ref: Mapped[str | None] = mapped_column(Text)
    request_hash: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        UniqueConstraint("organisation_id", "number", name="sales_org_number"),
        CheckConstraint("total_naira > 0", name="sales_total_pos"),
        CheckConstraint("paid_naira >= 0 AND paid_naira <= total_naira", name="sales_paid_range"),
        CheckConstraint("pay_mode IN ('full','deposit','later')", name="sales_pay_mode"),
        CheckConstraint("customer_id IS NOT NULL OR pay_mode = 'full'", name="sales_walkin_full_only"),
        CheckConstraint(
            "voided_by IS NULL OR void_requested_by IS NULL OR voided_by <> void_requested_by",
            name="sales_void_not_own",
        ),
        Index(
            "sales_client_ref", "sold_by", "client_ref", unique=True, postgresql_where=text("client_ref IS NOT NULL")
        ),
        Index("sales_wh_time", "warehouse_id", "created_at"),
        Index("sales_owed", "created_at", postgresql_where=text("paid_naira < total_naira AND voided_at IS NULL")),
    )


class SaleItem(db.Model):
    __tablename__ = "sale_items"
    sale_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("sales.id"), primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("products.id"), primary_key=True)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    price_naira: Mapped[int] = mapped_column(BigInteger, nullable=False)
    __table_args__ = (
        CheckConstraint("qty > 0", name="si_qty_pos"),
        CheckConstraint("price_naira >= 0", name="si_price_nonneg"),
    )


class SalePayment(db.Model):  # append-only
    __tablename__ = "sale_payments"
    id: Mapped[uuid.UUID] = uuid_pk()
    sale_id: Mapped[uuid.UUID] = fk("sales.id", nullable=False)
    amount_naira: Mapped[int] = mapped_column(BigInteger, nullable=False)
    method: Mapped[str] = mapped_column(Text, nullable=False)
    taken_by: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    client_ref: Mapped[str | None] = mapped_column(Text)
    request_hash: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        CheckConstraint("amount_naira > 0", name="sp_amount_pos"),
        CheckConstraint("method IN ('cash','transfer','card')", name="sp_method"),
        Index("sp_client_ref", "taken_by", "client_ref", unique=True, postgresql_where=text("client_ref IS NOT NULL")),
        Index("sp_sale", "sale_id"),
    )
