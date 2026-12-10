# app/blueprints/dev_whatsapp.py
"""Development only (APP_ENV=development): pretend a WhatsApp message arrived, without Meta.

`POST /api/v1/dev/whatsapp {"from": "+2348030001012", "text": "KADABU 123456"}` does what the real
webhook does. Never registered in test, staging or production.
"""

from flask import Blueprint, jsonify, request

from .. import whatsapp
from ..auth.otp import approve_from_whatsapp
from ..phones import PhoneError, normalise_phone

bp = Blueprint("dev_whatsapp", __name__)


@bp.post("/dev/whatsapp")
def fake_message():
    body = request.get_json(silent=True) or {}
    try:
        phone = normalise_phone(str(body.get("from", "")))
    except PhoneError:
        return jsonify({"outcome": "bad phone"}), 400
    return jsonify({"outcome": approve_from_whatsapp(phone, whatsapp.code_in(str(body.get("text", ""))))})
