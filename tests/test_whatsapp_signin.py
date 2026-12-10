"""WhatsApp sign-in: the app shows a code, the person sends it from their phone, the browser is signed in."""

import hashlib
import hmac
import json

import pytest

from app.config import Config, ConfigError
from tests.conftest import ORIGIN
from tests.test_phase1_foundation import PROD_OK

API = "/api/v1"
ABDULLAHI, MUSA, FATIMA, OWNER = "+2348030001012", "+2348030001003", "+2348030001009", "+2348030001002"
SECRET = "test-whatsapp-app-secret"


@pytest.fixture(autouse=True)
def whatsapp_channel(app):
    app.config["SIGNIN_CHANNEL"] = "whatsapp"
    app.extensions["wa_outbox"] = []
    yield
    app.config["SIGNIN_CHANNEL"] = "sms"


def payload(sender: str, text: str) -> dict:
    msg = {"from": sender.lstrip("+"), "id": "wamid.x", "type": "text", "text": {"body": text}}
    value = {"metadata": {"phone_number_id": "123"}, "messages": [msg]}
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "messages", "value": value}]}]}


def webhook(app, body: dict, secret: str = SECRET):
    raw = json.dumps(body).encode()
    sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return app.test_client().post(
        f"{API}/webhooks/whatsapp", data=raw, headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig}
    )


def start(c, phone):
    r = c.post(f"{API}/auth/otp/send", json={"phone": phone}, headers=ORIGIN)
    assert r.status_code == 200, r.json
    return r.json


def check(c):
    return c.post(f"{API}/auth/whatsapp/check", json={}, headers=ORIGIN)


def test_send_on_whatsapp_then_the_same_browser_is_signed_in(app, seeded):
    c = app.test_client()
    s = start(c, "0803 000 1012")
    wa = s["whatsapp"]
    assert s["channel"] == "whatsapp" and wa["text"].startswith("KADABU ") and wa["link"].startswith("https://wa.me/")
    assert app.extensions["sms_outbox"] == []  # nothing is texted
    assert check(c).json == {"status": "waiting"}
    assert webhook(app, payload(ABDULLAHI, "  " + wa["text"] + " ")).status_code == 200
    other = app.test_client()  # a different browser can't use it
    assert check(other).status_code == 401
    r = check(c)
    assert r.json["status"] == "signed_in" and r.json["activeRole"] == "po"
    assert c.get(f"{API}/me").status_code == 200
    assert app.extensions["wa_outbox"][-1][0] == ABDULLAHI.lstrip("+")
    assert check(c).status_code == 401  # used once, the cookie is gone


def test_the_code_from_another_phone_does_nothing(app, seeded):
    c = app.test_client()
    s = start(c, "0803 000 1012")
    webhook(app, payload(OWNER, s["whatsapp"]["text"]))  # someone else forwards it
    assert check(c).json == {"status": "waiting"}


def test_typing_the_shown_code_is_refused(app, seeded):
    c = app.test_client()
    code = start(c, "0803 000 1012")["whatsapp"]["text"].split()[1]
    r = c.post(f"{API}/auth/otp/verify", json={"phone": "0803 000 1012", "code": code}, headers=ORIGIN)
    assert r.status_code == 400 and r.json["error"]["code"] == "WRONG_CHANNEL"


def test_unknown_phone_looks_the_same_and_never_signs_in(app, seeded):
    c = app.test_client()
    s = start(c, "0803 999 0000")
    assert set(s) == {"channel", "whatsapp", "expiresInSeconds"}
    webhook(app, payload("+2348039990000", s["whatsapp"]["text"]))
    assert check(c).json == {"status": "waiting"}


def test_bad_signature_is_refused_and_wrong_codes_count(app, seeded):
    c = app.test_client()
    s = start(c, "0803 000 1012")
    assert webhook(app, payload(ABDULLAHI, s["whatsapp"]["text"]), secret="not-the-secret").status_code == 403
    assert check(c).json == {"status": "waiting"}
    for _ in range(5):
        webhook(app, payload(ABDULLAHI, "KADABU 000000"))
    webhook(app, payload(ABDULLAHI, s["whatsapp"]["text"]))  # too late: 5 wrong tries used this code up
    assert check(c).json == {"status": "waiting"}
    assert app.extensions["wa_outbox"][-1][1].startswith("Too many")


def test_invite_and_first_admin_pin_work_over_whatsapp(app, seeded):
    from app.extensions import db
    from app.models import User

    c = app.test_client()
    r = c.post(f"{API}/auth/invite", json={"phone": FATIMA, "inviteCode": "KD7Q2M"}, headers=ORIGIN)
    webhook(app, payload(FATIMA, r.json["whatsapp"]["text"]))
    assert check(c).json["status"] == "signed_in"

    musa = db.session.query(User).filter(User.phone == MUSA).one()
    musa.pin_hash = None
    db.session.commit()
    a = app.test_client()
    r = a.post(f"{API}/auth/admin/pin", json={"phone": MUSA}, headers=ORIGIN)
    assert r.json["next"] == "code"
    webhook(app, payload(MUSA, r.json["whatsapp"]["text"]))
    assert check(a).json["pinSetupRequired"] is True
    r = a.post(f"{API}/auth/admin/pin/set", json={"pin": "2468", "pinRepeat": "2468"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json["activeRole"] == "admin"


def test_webhook_setup_check(app):
    c = app.test_client()
    q = {"hub.mode": "subscribe", "hub.verify_token": "test-whatsapp-verify-token", "hub.challenge": "abc123"}
    r = c.get(f"{API}/webhooks/whatsapp", query_string=q)
    assert r.status_code == 200 and r.data == b"abc123"
    assert c.get(f"{API}/webhooks/whatsapp", query_string={**q, "hub.verify_token": "nope"}).status_code == 403


def test_production_needs_whatsapp_settings():
    with pytest.raises(ConfigError, match="WHATSAPP"):
        Config({**PROD_OK, "SIGNIN_CHANNEL": "whatsapp", "WHATSAPP_APP_SECRET": "", "WHATSAPP_NUMBER": ""}).validate()
    ok = {
        **PROD_OK,
        "SMS_PROVIDER": "console",  # not needed when codes come by WhatsApp
        "SIGNIN_CHANNEL": "whatsapp",
        "WHATSAPP_NUMBER": "+2348000000000",
        "WHATSAPP_APP_SECRET": "s" * 32,
        "WHATSAPP_VERIFY_TOKEN": "v" * 32,
    }
    Config(ok).validate()
