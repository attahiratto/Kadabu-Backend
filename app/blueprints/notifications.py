# app/blueprints/notifications.py
"""The bell, tab badges and Web Push subscriptions."""

from typing import Annotated

from flask import Blueprint, current_app, g, jsonify, request
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import delete, select

from ..auth.middleware import signed_in
from ..errors import ApiError
from ..extensions import db
from ..models import PushSubscription
from ..push import endpoint_allowed
from ..schemas.base import Strict, parse
from ..services import notifications as svc
from ..services.audit import audit

bp = Blueprint("notifications", __name__)

Key = Annotated[str, StringConstraints(min_length=8, max_length=200, pattern=r"^[A-Za-z0-9_\-=]+$")]


class PageQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cursor: Annotated[str, StringConstraints(max_length=80)] | None = None


class SubKeys(Strict):
    p256dh: Key
    auth: Key


class Subscribe(Strict):
    endpoint: Annotated[str, StringConstraints(min_length=10, max_length=1000)]
    keys: SubKeys
    expirationTime: int | None = None


class Unsubscribe(Strict):
    endpoint: Annotated[str, StringConstraints(min_length=10, max_length=1000)]


@bp.get("/notifications")
@signed_in
def notifications():
    q = PageQuery.model_validate(request.args.to_dict())
    return jsonify(svc.list_for_me(q.cursor))


@bp.post("/notifications/<uuid:notification_id>/read")
@signed_in
def read_one(notification_id):
    svc.mark_read(notification_id)
    return jsonify({"unreadCount": svc.unread_count(g.user.id)})


@bp.post("/notifications/read-all")
@signed_in
def read_all():
    svc.mark_all_read()
    return jsonify({"unreadCount": 0})


@bp.get("/me/badges")
@signed_in
def badges():
    return jsonify(svc.badges())


@bp.get("/push/key")
@signed_in
def push_key():
    return jsonify({"publicKey": current_app.config.get("VAPID_PUBLIC_KEY") or None})


@bp.post("/push/subscribe")
@signed_in
def subscribe():
    b = parse(Subscribe)
    if not endpoint_allowed(b.endpoint):
        raise ApiError(400, "VALIDATION", "That push address isn't from a known browser push service.")
    sub = db.session.execute(
        select(PushSubscription).where(PushSubscription.endpoint == b.endpoint).with_for_update()
    ).scalar_one_or_none()
    if sub is None:
        sub = PushSubscription(endpoint=b.endpoint, user_id=g.user.id)
        db.session.add(sub)
    # An endpoint already stored moves to this person and session (shared phones).
    sub.user_id, sub.session_id = g.user.id, g.session.id
    sub.p256dh, sub.auth = b.keys.p256dh, b.keys.auth
    audit("push.subscribe", "user", g.user.id)
    db.session.commit()
    return jsonify({"ok": True}), 201


@bp.delete("/push/subscribe")
@signed_in
def unsubscribe():
    b = parse(Unsubscribe)
    db.session.execute(
        delete(PushSubscription).where(PushSubscription.endpoint == b.endpoint, PushSubscription.user_id == g.user.id)
    )
    db.session.commit()
    return jsonify({"ok": True})
