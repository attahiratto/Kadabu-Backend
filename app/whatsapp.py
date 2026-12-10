# app/whatsapp.py
"""WhatsApp sign-in ("reverse" codes) through Meta's WhatsApp Cloud API.

The app shows a code and a link that opens WhatsApp with "KADABU 123456" ready to send to our
business number. Meta then calls our webhook with the message and the sender's number, which
WhatsApp has already verified. Messages people send to a business are free; we only reply
(optional, WHATSAPP_TOKEN) to say "You're signed in", which counts toward Meta's free monthly
allowance of service messages.
"""

import hashlib
import hmac
import logging
import re
from urllib.parse import quote

from flask import current_app

log = logging.getLogger(__name__)

PREFIX = "KADABU"
CODE_RE = re.compile(r"\b(\d{6})\b")
GRAPH = "https://graph.facebook.com/v21.0"


def message_text(code: str) -> str:
    return f"{PREFIX} {code}"


def instructions(code: str, expires_in: int) -> dict:
    """What the app shows: the number, the exact text and a link that opens WhatsApp with it."""
    number = current_app.config["WHATSAPP_NUMBER"]
    text = message_text(code)
    return {
        "channel": "whatsapp",
        "whatsapp": {
            "number": number,
            "text": text,
            "link": f"https://wa.me/{number.lstrip('+')}?text={quote(text)}",
        },
        "expiresInSeconds": expires_in,
    }


def code_in(text: str | None) -> str | None:
    m = CODE_RE.search(text or "")
    return m.group(1) if m else None


def signature_ok(raw: bytes, header: str | None) -> bool:
    """Meta signs every webhook with the app secret (X-Hub-Signature-256: sha256=<hex>)."""
    secret = current_app.config.get("WHATSAPP_APP_SECRET") or ""
    if not secret or not header or not header.startswith("sha256="):
        return False
    want = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, header.removeprefix("sha256="))


def text_messages(payload: dict) -> list[tuple[str, str]]:
    """(sender wa_id digits, text) for each text message in a webhook payload. Ignores the rest."""
    out = []
    our_id = current_app.config.get("WHATSAPP_PHONE_NUMBER_ID")
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            if our_id and (value.get("metadata") or {}).get("phone_number_id") != our_id:
                continue
            for m in value.get("messages") or []:
                if m.get("type") == "text" and isinstance(m.get("from"), str):
                    out.append((m["from"], (m.get("text") or {}).get("body") or ""))
    return out


REPLIES = {
    "approved": "Done. Go back to the Kadabu app: you're signed in. If this wasn't you, tell your Admin now.",
    "wrong": "That code doesn't match. Go back to the Kadabu app and tap the WhatsApp button again.",
    "locked": "Too many wrong codes. Wait a while or ask your Admin for help.",
}


def reply(to_digits: str, outcome: str) -> None:
    """Optional short answer to the sender. Skipped when no token is set, or for unknown senders."""
    text = REPLIES.get(outcome)
    token, number_id = current_app.config.get("WHATSAPP_TOKEN"), current_app.config.get("WHATSAPP_PHONE_NUMBER_ID")
    if not text:
        return
    if current_app.config["APP_ENV"] == "test":
        current_app.extensions.setdefault("wa_outbox", []).append((to_digits, text))
        return
    if not (token and number_id):
        return
    try:
        import requests

        requests.post(
            f"{GRAPH}/{number_id}/messages",
            json={"messaging_product": "whatsapp", "to": to_digits, "type": "text", "text": {"body": text}},
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        ).raise_for_status()
    except Exception:  # noqa: BLE001 - the sign-in already worked; a missing "done" reply is not fatal
        log.warning("whatsapp_reply_failed")
