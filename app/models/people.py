# app/models/people.py
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..extensions import db
from ._types import fk, now_col, org_fk, role_enum, ts, uuid_pk


class User(db.Model):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = uuid_pk()
    organisation_id: Mapped[uuid.UUID] = org_fk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    phone: Mapped[str] = mapped_column(Text, nullable=False)  # E.164
    warehouse_id: Mapped[uuid.UUID | None] = fk("warehouses.id")
    pin_hash: Mapped[str | None] = mapped_column(Text)
    pin_failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    pin_locked_until: Mapped[datetime | None] = ts()
    invite_code_hash: Mapped[str | None] = mapped_column(Text)
    invite_expires: Mapped[datetime | None] = ts()
    joined_at: Mapped[datetime | None] = ts()
    created_by: Mapped[uuid.UUID | None] = fk("users.id")
    created_at: Mapped[datetime] = now_col()
    removed_at: Mapped[datetime | None] = ts()

    role_rows: Mapped[list["UserRole"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (Index("users_phone_active", "phone", unique=True, postgresql_where=text("removed_at IS NULL")),)

    @property
    def roles(self) -> set[str]:
        return {r.role for r in self.role_rows}

    def has_role(self, role: str) -> bool:
        return role in self.roles

    @property
    def is_active(self) -> bool:
        return self.removed_at is None


class UserRole(db.Model):
    __tablename__ = "user_roles"
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(role_enum, primary_key=True)
    user: Mapped[User] = relationship(back_populates="role_rows")
    __table_args__ = (Index("user_roles_role", "role"),)


class Session(db.Model):
    __tablename__ = "sessions"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    # SHA-256 of a 32-byte random token. Unsalted on purpose so it can be looked up (audit H5).
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    active_role: Mapped[str | None] = mapped_column(role_enum)
    admin_verified_until: Mapped[datetime | None] = ts()
    pin_setup_until: Mapped[datetime | None] = ts()  # set only after an SMS code proved the phone (audit H2)
    created_at: Mapped[datetime] = now_col()
    last_seen_at: Mapped[datetime] = now_col()
    expires_at: Mapped[datetime] = ts(nullable=False)
    revoked_at: Mapped[datetime | None] = ts()
    __table_args__ = (Index("sessions_user", "user_id"),)


class OtpCode(db.Model):
    __tablename__ = "otp_codes"
    id: Mapped[uuid.UUID] = uuid_pk()
    phone: Mapped[str] = mapped_column(Text, nullable=False)
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    code_hash: Mapped[str] = mapped_column(Text, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    expires_at: Mapped[datetime] = ts(nullable=False)
    used_at: Mapped[datetime | None] = ts()
    approved_at: Mapped[datetime | None] = ts()  # WhatsApp: the code arrived from this phone
    browser_hash: Mapped[str | None] = mapped_column(Text)  # WhatsApp: only this browser may finish
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        CheckConstraint("purpose IN ('signin','admin','admin_setup','invite','phone_change')", name="otp_purpose"),
        Index("otp_codes_phone", "phone", "created_at"),
        Index("otp_codes_browser", "browser_hash", unique=True, postgresql_where=text("browser_hash IS NOT NULL")),
    )


class AuditLog(db.Model):  # append-only (trigger in the migration)
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    organisation_id: Mapped[uuid.UUID] = org_fk()
    actor_id: Mapped[uuid.UUID | None] = fk("users.id")
    actor_role: Mapped[str | None] = mapped_column(role_enum)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    entity: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[str] = mapped_column(Text, nullable=False)
    data: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = now_col()


class UserChangeRequest(db.Model):
    """Sensitive account changes an Admin cannot make alone (audit C3).

    kind = 'phone': takes effect only when the person signs in with a code sent to the
    new number; if the target holds `owner`, an Owner must approve first.
    kind = 'grant_owner': an Owner must approve before the role is added.
    """

    __tablename__ = "user_change_requests"
    id: Mapped[uuid.UUID] = uuid_pk()
    user_id: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    new_phone: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    requested_by: Mapped[uuid.UUID] = fk("users.id", nullable=False)
    decided_by: Mapped[uuid.UUID | None] = fk("users.id")
    decided_at: Mapped[datetime | None] = ts()
    applied_at: Mapped[datetime | None] = ts()
    created_at: Mapped[datetime] = now_col()
    __table_args__ = (
        CheckConstraint("kind IN ('phone','grant_owner')", name="ucr_kind"),
        CheckConstraint("status IN ('pending','approved','rejected','applied','cancelled')", name="ucr_status"),
        CheckConstraint("kind <> 'phone' OR new_phone IS NOT NULL", name="ucr_phone_needs_number"),
        Index("ucr_new_phone_open", "new_phone", postgresql_where=text("status = 'approved'")),
        Index("ucr_user", "user_id", "status"),
    )
