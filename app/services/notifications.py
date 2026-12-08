# app/services/notifications.py
"""Create notification rows inside the caller's transaction. Never notify the actor.

Push delivery is phase 7; the notification list is the source of truth.
"""

from collections.abc import Iterable

from flask import g
from sqlalchemy import select

from ..extensions import db
from ..models import Notification, User, UserRole


def active_users_with_role(role: str) -> list[User]:
    return list(
        db.session.execute(
            select(User).join(UserRole).where(UserRole.role == role, User.removed_at.is_(None))
        ).scalars()
    )


def notify(recipients: Iterable[User], kind: str, text: str, actor_id=None, **links) -> int:
    if actor_id is None and getattr(g, "user", None) is not None:
        actor_id = g.user.id
    seen = set()
    for u in recipients:
        if u.id == actor_id or u.id in seen:
            continue
        seen.add(u.id)
        db.session.add(Notification(user_id=u.id, actor_id=actor_id, kind=kind, text=text, **links))
    return len(seen)


def notify_role(role: str, kind: str, text: str, **links) -> int:
    return notify(active_users_with_role(role), kind, text, **links)


def notify_admins_security(text: str, phone: str | None = None) -> None:
    """Security alerts to every active Admin, in their own transaction."""
    subject = None
    if phone:
        subject = db.session.execute(
            select(User.id).where(User.phone == phone, User.removed_at.is_(None))
        ).scalar_one_or_none()
    notify(active_users_with_role("admin"), "alert", text, actor_id=None, subject_user_id=subject)
    db.session.commit()
