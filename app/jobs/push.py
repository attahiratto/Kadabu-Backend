# app/jobs/push.py
"""RQ task: send Web Push for new notification rows. Runs in the worker with its own app context."""

import logging

log = logging.getLogger(__name__)
_app = None


def _get_app():
    global _app
    if _app is None:
        from app import create_app

        _app = create_app()
    return _app


def deliver(ids: list[str]) -> None:
    with _get_app().app_context():
        send(ids)


def send(ids: list[str]) -> int:
    """Send each notification to every subscription of its person. Returns pushes sent."""
    from flask import current_app
    from pywebpush import WebPushException
    from sqlalchemy import delete, select

    from app import push
    from app.extensions import db
    from app.models import Notification, Order, PushSubscription, Sale, StockRequest

    cfg = current_app.config
    rows = db.session.execute(select(Notification).where(Notification.id.in_(ids))).scalars().all()
    sent, gone = 0, set()
    for n in rows:
        ref = None
        if n.order_id:
            ref = db.session.get(Order, n.order_id).number
        elif n.stock_request_id:
            ref = db.session.get(StockRequest, n.stock_request_id).number
        elif n.sale_id:
            ref = db.session.get(Sale, n.sale_id).number
        body = push.payload_for(n, ref)
        subs = db.session.execute(select(PushSubscription).where(PushSubscription.user_id == n.user_id)).scalars()
        for s in subs:
            if s.id in gone:
                continue
            info = {"endpoint": s.endpoint, "keys": {"p256dh": s.p256dh, "auth": s.auth}}
            try:
                push.webpush_call(info, body, cfg["VAPID_PRIVATE_KEY"], cfg["VAPID_SUBJECT"])
                sent += 1
            except WebPushException as e:
                status = getattr(e.response, "status_code", None)
                if status in (404, 410):
                    gone.add(s.id)
                else:
                    log.warning("push_failed", extra={"status": status})
            except Exception:  # noqa: BLE001
                log.exception("push_failed")
    if gone:
        db.session.execute(delete(PushSubscription).where(PushSubscription.id.in_(list(gone))))
        db.session.commit()
    return sent
