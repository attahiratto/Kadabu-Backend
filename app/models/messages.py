# app/models/messages.py
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, Index, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db
from ._types import fk, now_col, org_fk, ts, uuid_pk


class ExpenseClaim(db.Model):
    __tablename__ = "expense_claims"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    type_id: Mapped[uuid.UUID] = fk("expense_types.id", nullable=False)
    amount_naira: Mapped[int] = mapped_column(BigInteger, nullable=False)
    claimed_by: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    order_id: Mapped[uuid.UUID | None] = fk("orders.id")
    note: Mapped[str | None] = mapped_column(Text)
    file_id: Mapped[uuid.UUID | None] = fk("files.id")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    decided_by: Mapped[uuid.UUID | None] = fk("users.id")
    decided_at: Mapped[datetime | None] = ts()
    decision_note: Mapped[str | None] = mapped_column(Text)
    paid_by: Mapped[uuid.UUID | None] = fk("users.id")
    paid_at: Mapped[datetime | None] = ts()
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        CheckConstraint("amount_naira > 0", name="ec_amount_pos"),
        CheckConstraint("status IN ('pending','approved','rejected','reimbursed')", name="ec_status"),
        CheckConstraint("decided_by IS NULL OR decided_by <> claimed_by", name="ec_not_own_decision"),
        CheckConstraint("paid_by IS NULL OR paid_by <> claimed_by", name="ec_not_own_payment"),
        Index("ec_status", "status"),
        Index("ec_claimed_by", "claimed_by", "created_at"),
    )


class Notification(db.Model):
    __tablename__ = "notifications"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    actor_id: Mapped[uuid.UUID | None] = fk("users.id")
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    order_id: Mapped[uuid.UUID | None] = fk("orders.id")
    expense_id: Mapped[uuid.UUID | None] = fk("expense_claims.id")
    stock_request_id: Mapped[uuid.UUID | None] = fk("stock_requests.id")
    sale_id: Mapped[uuid.UUID | None] = fk("sales.id")
    user_change_id: Mapped[uuid.UUID | None] = fk("user_change_requests.id")
    subject_user_id: Mapped[uuid.UUID | None] = fk("users.id")
    read_at: Mapped[datetime | None] = ts()
    done_label: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        CheckConstraint("actor_id IS NULL OR actor_id <> user_id", name="notif_not_to_actor"),
        Index("notifications_user", "user_id", "created_at"),
        Index("notifications_order", "order_id"),
        Index("notifications_expense", "expense_id"),
        Index("notifications_stock_request", "stock_request_id"),
        Index("notifications_sale", "sale_id"),
    )


class PushSubscription(db.Model):
    __tablename__ = "push_subscriptions"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    session_id: Mapped[uuid.UUID | None] = fk("sessions.id")  # removed on logout (audit H3)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    p256dh: Mapped[str] = mapped_column(Text, nullable=False)
    auth: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (CheckConstraint("endpoint LIKE 'https://%'", name="push_https"),)
