# app/models/_types.py
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Enum, ForeignKey, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

ROLES = ("admin", "owner", "po", "manager", "pos")
role_enum = Enum(*ROLES, name="role_code")

ORDER_STATUSES = ("assigned", "invoiced", "in_transit", "delivered", "review", "received", "cancelled")
order_status_enum = Enum(*ORDER_STATUSES, name="order_status")

MOVEMENT_KINDS = ("delivery", "sale", "sale_void", "loss", "count_fix", "spot_check", "opening", "shortfall")
movement_kind_enum = Enum(*MOVEMENT_KINDS, name="movement_kind")


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()"))


def fk(target: str, nullable: bool = True, **kw) -> Mapped:
    return mapped_column(UUID(as_uuid=True), ForeignKey(target), nullable=nullable, **kw)


def org_fk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), ForeignKey("organisations.id"), nullable=False, index=True)


def now_col() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def ts(nullable: bool = True) -> Mapped:
    return mapped_column(DateTime(timezone=True), nullable=nullable)


__all__ = [
    "BigInteger",
    "DateTime",
    "JSONB",
    "Text",
    "UUID",
    "fk",
    "ts",
    "uuid_pk",
    "now_col",
    "role_enum",
    "order_status_enum",
    "movement_kind_enum",
    "ROLES",
    "ORDER_STATUSES",
    "MOVEMENT_KINDS",
]
