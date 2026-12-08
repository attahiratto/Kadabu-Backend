# app/blueprints/auth.py
from typing import Annotated, Literal

from flask import Blueprint, g, jsonify, request
from pydantic import StringConstraints, model_validator

from ..auth import service
from ..auth.middleware import requires, signed_in
from ..auth.sessions import clear_cookie, revoke_session, set_cookie
from ..extensions import client_ip, db, limiter
from ..phones import PhoneError, normalise_phone
from ..schemas.base import HasPhone, Strict, parse

bp = Blueprint("auth", __name__)

Code = Annotated[str, StringConstraints(pattern=r"^\d{6}$")]
Pin = Annotated[str, StringConstraints(pattern=r"^\d{4,6}$")]
Invite = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{6}$")]
Role = Literal["admin", "owner", "po", "manager", "pos"]


def phone_key() -> str:
    """Rate-limit key: the normalised phone in the body (per-phone limits are the main control, audit H7)."""
    body = request.get_json(silent=True) or {}
    raw = body.get("phone") if isinstance(body, dict) else None
    try:
        return "phone:" + normalise_phone(raw)
    except PhoneError:
        return "phone:invalid"


def phone_ip_key() -> str:
    return phone_key() + "|ip:" + client_ip()


def ip_key() -> str:
    return "ip:" + client_ip()


SENT = {"sent": True, "expiresInSeconds": 300}


class SendCode(HasPhone):
    pass


class VerifyCode(HasPhone):
    code: Code


class InviteBody(HasPhone):
    inviteCode: Invite


class PinBody(HasPhone):
    pin: Pin | None = None


class SetPin(Strict):
    pin: Pin
    pinRepeat: Pin

    @model_validator(mode="after")
    def _match(self):
        if self.pin != self.pinRepeat:
            raise ValueError("The two PINs don't match.")
        return self


class RoleBody(Strict):
    role: Role
    pin: Pin | None = None


@bp.post("/auth/otp/send")
@limiter.limit("3 per 15 minutes", key_func=phone_key)
@limiter.limit("20 per hour", key_func=ip_key)
def otp_send():
    body = parse(SendCode)
    service.send_signin_code(body.phone)
    return jsonify(SENT)


@bp.post("/auth/invite")
@limiter.limit("5 per 15 minutes", key_func=phone_key)
@limiter.limit("20 per hour", key_func=ip_key)
def invite():
    body = parse(InviteBody)
    service.send_invite_code(body.phone, body.inviteCode)
    return jsonify(SENT)


@bp.post("/auth/otp/verify")
@limiter.limit("30 per 15 minutes", key_func=ip_key)
def otp_verify():
    body = parse(VerifyCode)
    result = service.verify_and_sign_in(body.phone, body.code)
    resp = jsonify(result["body"])
    set_cookie(resp, result["token"])
    return resp


@bp.post("/auth/admin/pin")
@limiter.limit("5 per 15 minutes", key_func=phone_ip_key)
@limiter.limit("20 per hour", key_func=ip_key)
def admin_pin():
    body = parse(PinBody)
    service.admin_pin_step(body.phone, body.pin)
    return jsonify({"next": "code", **SENT})


@bp.post("/auth/admin/pin/set")
@signed_in
def admin_pin_set():
    body = parse(SetPin)
    return jsonify(service.set_first_pin(g.user, g.session, body.pin))


@bp.post("/auth/owner/pin")
@requires("auth.owner_pin")
@limiter.limit("5 per 15 minutes")
def owner_pin_set():
    body = parse(SetPin)
    service.set_owner_pin(g.user, g.session, body.pin)
    return jsonify({"ok": True})


@bp.post("/auth/role")
@signed_in
@limiter.limit("10 per 15 minutes")
def switch_role():
    body = parse(RoleBody)
    return jsonify(service.switch_role(g.user, g.session, body.role, body.pin))


@bp.post("/auth/logout")
@signed_in
def logout():
    revoke_session(g.session)
    db.session.commit()
    resp = jsonify({"ok": True})
    clear_cookie(resp)
    return resp


@bp.get("/me")
@signed_in
def me():
    return jsonify(service.signin_body(g.user, g.session))
