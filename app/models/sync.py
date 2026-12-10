# app/models/sync.py
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Index, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db
from ._types import fk, now_col, org_fk, ts, uuid_pk


class SyncReceipt(db.Model):
    """One action recorded offline and sent later, keyed by the phone's clientRef (migration 0005).

    The receipt is saved in the same transaction as the work it records, so an action is never
    applied twice and a retried batch gets the same answer back.
    """

    __tablename__ = "sync_receipts"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    user_id: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    client_ref: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    request_hash: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = ts(nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    result: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        CheckConstraint("status IN ('accepted','flagged','rejected')", name="sync_status"),
        UniqueConstraint("user_id", "client_ref", name="sync_receipts_user_ref"),
        Index("sync_receipts_user_time", "user_id", "created_at"),
    )
