# app/auth/sessions.py
from datetime import UTC, datetime, timedelta

from flask import current_app
from sqlalchemy import delete, select, update

from ..extensions import db
from ..models import PushSubscription, Session, User
from .hashing import new_session_token, token_digest

SESSION_DAYS = 30
ADMIN_VERIFIED_HOURS = 12
SLIDE_EVERY = timedelta(minutes=5)  # audit L7: don't write on every 30-second poll


def now() -> datetime:
    return datetime.now(UTC)


def start_session(
    user: User, active_role: str | None, admin_verified: bool = False, pin_setup: bool = False
) -> tuple[Session, str]:
    """Always a brand-new token, so a token planted before sign-in is worthless."""
    token = new_session_token()
    t = now()
    s = Session(
        user_id=user.id,
        token_hash=token_digest(token),
        active_role=active_role,
        admin_verified_until=t + timedelta(hours=ADMIN_VERIFIED_HOURS) if admin_verified else None,
        pin_setup_until=t + timedelta(minutes=10) if pin_setup else None,
        expires_at=t + timedelta(days=SESSION_DAYS),
    )
    db.session.add(s)
    return s, token


def load_session(token: str | None) -> tuple[Session, User] | None:
    if not token or len(token) > 100:
        return None
    t = now()
    row = db.session.execute(
        select(Session, User)
        .join(User, User.id == Session.user_id)
        .where(Session.token_hash == token_digest(token), Session.revoked_at.is_(None), Session.expires_at > t)
    ).first()
    if row is None:
        return None
    s, user = row
    if user.removed_at is not None:
        return None
    changed = False
    # Re-check the active role against the database on every request (audit M8).
    if s.active_role is not None and s.active_role not in user.roles:
        s.active_role = None
        changed = True
    if s.admin_verified_until and "admin" not in user.roles:
        s.admin_verified_until = None
        changed = True
    if t - s.last_seen_at > SLIDE_EVERY:
        s.last_seen_at = t
        s.expires_at = t + timedelta(days=SESSION_DAYS)
        changed = True
    if changed:
        db.session.commit()
    return s, user


def revoke_all_sessions(user_id) -> None:
    ids = select(Session.id).where(Session.user_id == user_id, Session.revoked_at.is_(None))
    db.session.execute(delete(PushSubscription).where(PushSubscription.session_id.in_(ids)))
    db.session.execute(
        update(Session).where(Session.user_id == user_id, Session.revoked_at.is_(None)).values(revoked_at=now())
    )


def revoke_session(s: Session) -> None:
    db.session.execute(delete(PushSubscription).where(PushSubscription.session_id == s.id))
    s.revoked_at = now()


def set_cookie(resp, token: str) -> None:
    resp.set_cookie(
        current_app.config["SESSION_COOKIE_NAME"],
        token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        secure=current_app.config["SESSION_COOKIE_SECURE"],
        samesite="Lax",
        path="/",
    )


def clear_cookie(resp) -> None:
    resp.delete_cookie(
        current_app.config["SESSION_COOKIE_NAME"],
        path="/",
        secure=current_app.config["SESSION_COOKIE_SECURE"],
        httponly=True,
        samesite="Lax",
    )
