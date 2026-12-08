# app/push.py
"""Web Push: a nudge after a notification row is saved. The bell list stays the source of truth.

New notification rows are collected when the session flushes and sent only after the
transaction commits (nothing is pushed for work that rolled back). With Redis the send runs
in an RQ worker; without Redis (development) it runs inline. With no VAPID keys push is off.
"""

import json
import logging
from urllib.parse import urlsplit

from flask import current_app
from sqlalchemy import event

log = logging.getLogger(__name__)

# Known browser push services only, so the server can't be made to call internal addresses.
PUSH_HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com")
PUSH_HOST_SUFFIXES = (".push.apple.com", ".notify.windows.com")


def endpoint_allowed(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return (
        parts.scheme == "https"
        and parts.port in (None, 443)
        and not parts.username
        and (host in PUSH_HOSTS or host.endswith(PUSH_HOST_SUFFIXES))
    )


def push_enabled(app) -> bool:
    return bool(app.config.get("VAPID_PRIVATE_KEY"))


_hooks_registered = False


def register_push_hooks(app, db) -> None:
    global _hooks_registered

    @app.after_request
    def _send_pending(resp):
        from flask import g

        ids = g.pop("push_pending", None)
        if ids:
            from .jobs.push import send

            try:
                send(ids)
            except Exception:  # noqa: BLE001
                log.exception("push_inline_failed")
        return resp

    if _hooks_registered:
        return
    _hooks_registered = True
    from .models import Notification

    @event.listens_for(db.session, "after_flush")
    def _collect(session, _ctx):
        new = [o.id for o in session.new if isinstance(o, Notification)]
        if new:
            session.info.setdefault("push_ids", []).extend(new)

    @event.listens_for(db.session, "after_commit")
    def _send(session):
        ids = session.info.pop("push_ids", None)
        if ids:
            try:
                enqueue(ids)
            except Exception:  # noqa: BLE001 - push is a nudge; never break the request
                log.exception("push_enqueue_failed")

    @event.listens_for(db.session, "after_rollback")
    def _forget(session):
        session.info.pop("push_ids", None)


def enqueue(ids) -> None:
    app = current_app._get_current_object()
    if not push_enabled(app):
        return
    ids = [str(i) for i in ids]
    url = app.config.get("REDIS_URL")
    if url:
        try:
            import redis
            from rq import Queue

            Queue("push", connection=redis.Redis.from_url(url, socket_timeout=2)).enqueue(
                "app.jobs.push.deliver", ids, ttl=3600
            )
            return
        except Exception:  # noqa: BLE001
            log.warning("push_queue_unavailable_skipping")
            return
    # No Redis (development and tests): send when the request finishes, outside the transaction.
    from flask import g, has_request_context

    if has_request_context():
        g.setdefault("push_pending", []).extend(ids)


def webpush_call(subscription: dict, payload: str, private_key: str, subject: str) -> None:
    """Separate so tests can replace it."""
    from pywebpush import webpush

    webpush(subscription, payload, vapid_private_key=private_key, vapid_claims={"sub": subject}, ttl=86400)


def payload_for(n, ref: str | None) -> str:
    from .services.notifications import TITLES

    url = "/notifications"
    if n.order_id and ref:
        url = f"/orders/{ref}"
    elif n.stock_request_id and ref:
        url = f"/stock-requests/{ref}"
    elif n.sale_id and ref:
        url = f"/sales/{ref}"
    elif n.expense_id:
        url = f"/expenses/{n.expense_id}"
    return json.dumps({"title": TITLES.get(n.kind, "Kadabu"), "body": n.text, "url": url, "id": str(n.id)})
