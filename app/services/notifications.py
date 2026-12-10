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


# ---------- reading: the bell, task buttons and tab badges ----------

TITLES = {
    "order": "New order",
    "road": "On the road",
    "delay": "Delay",
    "delivered": "Truck arrived",
    "alert": "Needs attention",
    "received": "Stock received",
    "stock": "Stock",
    "expense": "Expense claim",
    "sold": "Sale",
    "void": "Void a sale",
    "joined": "New person",
    "info": "Account",
    "sync": "Offline work",
}


def _link(n: Notification) -> dict | None:
    """The linked record's current state and the buttons the caller may press now (rule functions)."""
    from ..auth.middleware import current_role
    from ..models import ExpenseClaim, Order, Sale, StockRequest, UserChangeRequest
    from ..rules import deciders
    from ..rules.deciders import SessionLike

    role, me, s = current_role(), g.user, SessionLike(active_role=current_role())
    if n.order_id:
        o = db.session.get(Order, n.order_id)
        from .orders import can_flags, items_of

        can = can_flags(o, items_of(o)) if role in ("po", "owner", "manager") else {}
        buttons = []
        if can.get("count"):
            buttons.append("count")
        if can.get("decideMismatch"):
            buttons.append("reviewMismatch")
        return {
            "type": "order",
            "id": str(o.id),
            "ref": o.number,
            "status": o.status,
            "url": f"/orders/{o.number}",
            "buttons": buttons or ["open"],
        }
    if n.stock_request_id:
        r = db.session.get(StockRequest, n.stock_request_id)
        can = deciders.can_decide_stock_request(me, s, r)
        return {
            "type": "stock_request",
            "id": str(r.id),
            "ref": r.number,
            "status": r.status,
            "url": f"/stock-requests/{r.number}",
            "buttons": ["approve", "reject"] if can else ["open"],
        }
    if n.expense_id:
        c = db.session.get(ExpenseClaim, n.expense_id)
        may = deciders.can_decide_expense(me, s, c)
        buttons = (
            ["approve", "reject"]
            if may and c.status == "pending"
            else ["pay"]
            if may and c.status == "approved"
            else ["open"]
        )
        return {"type": "expense", "id": str(c.id), "status": c.status, "url": f"/expenses/{c.id}", "buttons": buttons}
    if n.sale_id:
        sale = db.session.get(Sale, n.sale_id)
        status = "voided" if sale.voided_at else "void_requested" if sale.void_requested_at else "open"
        can = deciders.can_decide_void(me, s, sale)
        return {
            "type": "sale",
            "id": str(sale.id),
            "ref": sale.number,
            "status": status,
            "url": f"/sales/{sale.number}",
            "buttons": ["approveVoid", "rejectVoid"] if can else ["open"],
        }
    if n.user_change_id:
        req = db.session.get(UserChangeRequest, n.user_change_id)
        can = (
            role == "owner"
            and req.status == "pending"
            and req.requested_by != me.id
            and not (req.kind == "grant_owner" and req.user_id == me.id)
        )
        return {
            "type": "user_change",
            "id": str(req.id),
            "status": req.status,
            "url": "/people/changes",
            "buttons": ["approve", "reject"] if can else ["open"],
        }
    if n.subject_user_id:
        return {
            "type": "person",
            "id": str(n.subject_user_id),
            "status": None,
            "url": f"/people/{n.subject_user_id}",
            "buttons": ["open"],
        }
    return None


def notification_out(n: Notification, actor_name: str | None) -> dict:
    link = _link(n)
    if link is not None and n.done_label:
        link["buttons"] = []
    return {
        "id": str(n.id),
        "kind": n.kind,
        "title": TITLES.get(n.kind, "Update"),
        "text": n.text,
        "actor": actor_name,
        "at": n.created_at.isoformat(),
        "read": n.read_at is not None,
        "doneLabel": n.done_label,
        "link": link,
    }


def unread_count(user_id) -> int:
    return db.session.execute(
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
    ).scalar_one()


def list_for_me(cursor, limit: int = 30) -> dict:
    from sqlalchemy.orm import aliased

    from .paging import next_cursor, paged

    actor = aliased(User)
    q = (
        select(Notification, actor.name)
        .outerjoin(actor, actor.id == Notification.actor_id)
        .where(Notification.user_id == g.user.id)
    )
    rows = db.session.execute(paged(q, Notification, cursor).limit(limit + 1)).all()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [notification_out(n, a) for n, a in rows],
        "unreadCount": unread_count(g.user.id),
        "nextCursor": next_cursor(rows[-1][0]) if more and rows else None,
    }


def mark_read(notification_id) -> None:
    from sqlalchemy import update

    from ..errors import ApiError

    done = db.session.execute(
        update(Notification)
        .where(Notification.id == notification_id, Notification.user_id == g.user.id)
        .values(read_at=func.coalesce(Notification.read_at, func.now()))
    )
    if done.rowcount != 1:
        raise ApiError(404, "NOT_FOUND", "Notification not found.")
    db.session.commit()


def mark_all_read() -> int:
    from sqlalchemy import update

    done = db.session.execute(
        update(Notification)
        .where(Notification.user_id == g.user.id, Notification.read_at.is_(None))
        .values(read_at=func.now())
    )
    db.session.commit()
    return done.rowcount


def badges() -> dict:
    """Counts per tab for the active role: things waiting on this person, plus unread updates."""
    from ..auth.middleware import current_role
    from ..models import ExpenseClaim, Order, Sale, StockRequest, UserChangeRequest
    from ..rules import deciders
    from ..rules.deciders import SessionLike

    me, role = g.user, current_role()
    s = SessionLike(active_role=role)
    org = me.organisation_id

    def unread(*cols) -> int:
        return db.session.execute(
            select(func.count())
            .select_from(Notification)
            .where(
                Notification.user_id == me.id,
                Notification.read_at.is_(None),
                *[c.is_not(None) for c in cols],
            )
        ).scalar_one()

    out = {"bell": unread_count(me.id), "orders": 0, "stock": 0, "sales": 0, "expenses": 0, "people": 0}
    if role in ("po", "owner", "manager"):
        from .orders import items_of, org_users

        review = (
            db.session.execute(select(Order).where(Order.organisation_id == org, Order.status == "review"))
            .scalars()
            .all()
        )
        to_decide = sum(1 for o in review if deciders.can_decide_mismatch(me, s, o, items_of(o), org_users()))
        to_count = 0
        if role == "manager":
            to_count = db.session.execute(
                select(func.count()).select_from(Order).where(Order.status == "delivered", Order.counter_id == me.id)
            ).scalar_one()
        out["orders"] = to_decide + to_count + unread(Notification.order_id)
    if role == "po":
        out["stock"] = db.session.execute(
            select(func.count())
            .select_from(StockRequest)
            .where(
                StockRequest.organisation_id == org,
                StockRequest.status == "pending",
                StockRequest.requested_by != me.id,
            )
        ).scalar_one()
        out["sales"] = db.session.execute(
            select(func.count())
            .select_from(Sale)
            .where(
                Sale.organisation_id == org,
                Sale.void_requested_at.is_not(None),
                Sale.voided_at.is_(None),
                Sale.void_requested_by != me.id,
            )
        ).scalar_one()
        out["expenses"] = unread(Notification.expense_id)
    elif role == "manager":
        out["stock"] = unread(Notification.stock_request_id)
    elif role == "pos":
        out["sales"] = unread(Notification.sale_id)
    elif role == "owner":
        out["expenses"] = db.session.execute(
            select(func.count())
            .select_from(ExpenseClaim)
            .where(
                ExpenseClaim.organisation_id == org,
                ExpenseClaim.status.in_(("pending", "approved")),
                ExpenseClaim.claimed_by != me.id,
            )
        ).scalar_one()
        out["sales"] = unread(Notification.sale_id)
        out["people"] = db.session.execute(
            select(func.count())
            .select_from(UserChangeRequest)
            .join(User, User.id == UserChangeRequest.user_id)
            .where(
                User.organisation_id == org,
                UserChangeRequest.status == "pending",
                UserChangeRequest.requested_by != me.id,
            )
        ).scalar_one()
    elif role == "admin":
        out["people"] = unread(Notification.subject_user_id)
    return out
