# app/models/setup.py
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Index, Integer, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db
from ._types import fk, now_col, org_fk, ts, uuid_pk


class Warehouse(db.Model):
    __tablename__ = "warehouses"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    city: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = now_col()
    archived_at: Mapped[datetime | None] = ts()


class Product(db.Model):
    __tablename__ = "products"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    price_naira: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = now_col()
    archived_at: Mapped[datetime | None] = ts()
    __table_args__ = (CheckConstraint("price_naira >= 0", name="products_price_nonneg"),)


class ExpenseType(db.Model):
    __tablename__ = "expense_types"
    __table_args__ = (UniqueConstraint("organisation_id", "name", name="expense_types_org_name"),)
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    archived_at: Mapped[datetime | None] = ts()


class Driver(db.Model):
    __tablename__ = "drivers"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    phone: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[uuid.UUID | None] = fk("users.id")
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (Index("drivers_org_phone", "organisation_id", "phone", unique=True),)


class File(db.Model):
    """An uploaded photo. Linked to exactly one record once attached (audit H4)."""

    __tablename__ = "files"
    id: Mapped[uuid.UUID] = uuid_pk()
    storage_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    mime: Mapped[str] = mapped_column(Text, nullable=False)
    bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    uploaded_by: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    entity: Mapped[str | None] = mapped_column(Text)  # 'order' | 'stock_request' | 'expense_claim'
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    attached_at: Mapped[datetime | None] = ts()
    client_ref: Mapped[str | None] = mapped_column(Text)  # a retried upload reuses its slot (migration 0005)
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        CheckConstraint("kind IN ('invoice','damage','receipt','stock')", name="files_kind"),
        CheckConstraint("mime IN ('image/jpeg','image/png','image/webp')", name="files_mime"),
        CheckConstraint("bytes > 0 AND bytes <= 8388608", name="files_size"),
        CheckConstraint(
            "(entity IS NULL AND entity_id IS NULL AND attached_at IS NULL) OR "
            "(entity IN ('order','stock_request','expense_claim') "
            "AND entity_id IS NOT NULL AND attached_at IS NOT NULL)",
            name="files_link_complete",
        ),
        Index("files_entity", "entity", "entity_id"),
        Index(
            "files_client_ref",
            "uploaded_by",
            "client_ref",
            unique=True,
            postgresql_where=text("client_ref IS NOT NULL"),
        ),
    )
