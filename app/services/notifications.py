# app/services/notifications.py
"""Create notification rows inside the caller's transaction. Never notify the actor.

Push delivery is phase 7; the notification list is the source of truth.
"""

from collections.abc import Iterable

from flask import g
from sqlalchemy import func, select

from ..extensions import db
from ..models import Notification, User, UserRole


def active_users_with_role(role: str, organisation_id=None) -> list[User]:
    """Active people holding a role, in the given (default: current) organisation."""
    from ..tenancy import current_organisation_id

    org = organisation_id or current_organisation_id()
    return list(
        db.session.execute(
            select(User)
            .join(UserRole)
            .where(UserRole.role == role, User.organisation_id == org, User.removed_at.is_(None))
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


def notify_admins_security(text: str, phone: str | None = None, organisation_id=None) -> None:
    """Security alerts to every active Admin of the person's organisation, in their own transaction."""
    subject = None
    if phone:
        subject = db.session.execute(
            select(User).where(User.phone == phone, User.removed_at.is_(None))
        ).scalar_one_or_none()
        if subject is not None:
            organisation_id = subject.organisation_id
    notify(
        active_users_with_role("admin", organisation_id),
        "alert",
        text,
        actor_id=None,
        subject_user_id=subject.id if subject is not None else None,
    )
    db.session.commit()


def mark_done(label: str, user_ids=None, kinds=None, **links) -> None:
    """A task finished anywhere: its notifications show the outcome instead of buttons."""
    from sqlalchemy import update

    q = update(Notification).where(Notification.done_label.is_(None))
    for k, v in links.items():
        q = q.where(getattr(Notification, k) == v)
    if user_ids is not None:
        q = q.where(Notification.user_id.in_(list(user_ids)))
    if kinds is not None:
        q = q.where(Notification.kind.in_(list(kinds)))
    db.session.execute(q.values(done_label=label, read_at=func.coalesce(Notification.read_at, func.now())))
