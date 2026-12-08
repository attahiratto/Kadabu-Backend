# app/sms.py
"""SMS is used only for sign-in codes and account-security notices.

Messages go through the RQ queue with retries. If Redis is down, the message is
sent directly so sign-in keeps working (audit M11).
"""

import logging

from flask import current_app

log = logging.getLogger(__name__)


class SmsNotConfigured(RuntimeError):
    pass


def send_sms(phone: str, text: str) -> None:
    """Call only after the database transaction that created the code has committed."""
    url = current_app.config.get("REDIS_URL")
    if url:
        try:
            import redis
            from rq import Queue, Retry

            q = Queue("sms", connection=redis.Redis.from_url(url, socket_timeout=2))
            # Short retry window: a sign-in code is useless after 5 minutes.
            q.enqueue("app.jobs.sms.deliver", phone, text, retry=Retry(max=2, interval=[10, 30]), ttl=240)
            return
        except Exception:  # noqa: BLE001
            log.warning("sms_queue_unavailable_sending_directly")
    deliver(phone, text, current_app.config["SMS_PROVIDER"], current_app.config["APP_ENV"])


def deliver(phone: str, text: str, provider: str, app_env: str) -> None:
    if provider == "console":
        if app_env == "test":
            current_app.extensions.setdefault("sms_outbox", []).append((phone, text))
        else:
            print(f"[SMS to {phone}] {text}", flush=True)  # development only; refused elsewhere by config
        return
    # Provider not chosen yet (guide: Open questions). Add Termii / Africa's Talking here.
    raise SmsNotConfigured(f"SMS provider {provider!r} is not integrated yet")
