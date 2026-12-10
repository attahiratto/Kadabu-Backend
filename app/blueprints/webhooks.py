# app/blueprints/webhooks.py
"""Meta's WhatsApp Cloud API calls these. Not for people or the app."""

from flask import Blueprint, current_app, jsonify, request

from .. import whatsapp
from ..auth.hashing import same
from ..auth.otp import approve_from_whatsapp
from ..extensions import limiter
from ..phones import PhoneError, normalise_phone

bp = Blueprint("webhooks", __name__)


@bp.get("/webhooks/whatsapp")
@limiter.exempt
def verify():
    """One-time check when the webhook is set up in Meta's dashboard."""
    token = current_app.config.get("WHATSAPP_VERIFY_TOKEN") or ""
    args = request.args
    if token and args.get("hub.mode") == "subscribe" and same(args.get("hub.verify_token") or "", token):
        return args.get("hub.challenge", ""), 200, {"Content-Type": "text/plain"}
    return "", 403


@bp.post("/webhooks/whatsapp")
@limiter.exempt
def receive():
    if not whatsapp.signature_ok(request.get_data(cache=True), request.headers.get("X-Hub-Signature-256")):
        return "", 403
    handle(request.get_json(silent=True) or {})
    return jsonify({"ok": True})  # always 200 once signed, or Meta keeps retrying


def handle(payload: dict) -> None:
    for sender, text in whatsapp.text_messages(payload):
        try:
            phone = normalise_phone("+" + sender.lstrip("+"))
        except PhoneError:
            continue
        outcome = approve_from_whatsapp(phone, whatsapp.code_in(text))
        whatsapp.reply(sender, outcome)
