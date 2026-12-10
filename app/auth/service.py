# app/auth/service.py
"""Sign-in flows. Responses never reveal whether a phone belongs to anyone."""

from datetime import timedelta

from sqlalchemy import select

from ..errors import ApiError
from ..extensions import db
from ..models import Organisation, Session, User, UserChangeRequest
from ..services.audit import audit
from ..services.notifications import active_users_with_role, notify, notify_admins_security
from .hashing import hash_secret, verify_secret
from .otp import issue_code, take_approved, verify_code
from .sessions import ADMIN_VERIFIED_HOURS, now, revoke_all_sessions, start_session

PIN_LOCK_TRIES = 20  # per account; per phone+IP the rate limiter allows 5 per 15 minutes (audit M16)
PIN_LOCK_MINUTES = 60


def active_user_by_phone(phone: str, lock: bool = False) -> User | None:
    q = select(User).where(User.phone == phone, User.removed_at.is_(None))
    if lock:
        q = q.with_for_update()
    return db.session.execute(q).scalar_one_or_none()


def approved_phone_change(phone: str) -> UserChangeRequest | None:
    return db.session.execute(
        select(UserChangeRequest)
        .where(
            UserChangeRequest.kind == "phone",
            UserChangeRequest.new_phone == phone,
            UserChangeRequest.status == "approved",
        )
        .order_by(UserChangeRequest.created_at.desc())
        .limit(1)
    ).scalar_one_or_none()


# ---- Normal sign-in ----


# Each "send" returns the code only on the WhatsApp channel (shown in the app), else None.
# An unknown phone gets no code stored and the same response (the caller shows a decoy code).


def send_signin_code(phone: str, browser_hash: str | None = None) -> str | None:
    user = active_user_by_phone(phone)
    if user is not None and user.joined_at is not None:
        return issue_code(phone, "signin", browser_hash)
    if approved_phone_change(phone) is not None:
        return issue_code(phone, "phone_change", browser_hash)
    return None


def send_invite_code(phone: str, invite_code: str, browser_hash: str | None = None) -> str | None:
    user = active_user_by_phone(phone)
    ok = user is not None and user.joined_at is None and user.invite_expires is not None and user.invite_expires > now()
    if verify_secret(user.invite_code_hash if ok else None, invite_code.upper()) and ok:
        return issue_code(phone, "invite", browser_hash)
    return None


def verify_and_sign_in(phone: str, code: str) -> dict:
    """SMS channel: the person typed the code we texted."""
    otp = verify_code(phone, code)
    return finish_sign_in(phone, otp.purpose)


def finish_whatsapp_sign_in(browser_hash: str) -> dict | None:
    """WhatsApp channel: None while the code hasn't arrived yet, else the signed-in result."""
    otp = take_approved(browser_hash)
    if otp is None:
        return None
    return finish_sign_in(otp.phone, otp.purpose)


def finish_sign_in(phone: str, purpose: str) -> dict:
    """The phone is proven (typed SMS code or WhatsApp message). Start the right kind of session."""

    if purpose == "phone_change":
        req = approved_phone_change(phone)
        if req is None:
            db.session.commit()
            raise ApiError(401, "CODE_EXPIRED", "This code has expired. Ask for a new one.")
        if active_user_by_phone(phone) is not None:
            req.status = "cancelled"
            db.session.commit()
            raise ApiError(409, "PHONE_TAKEN", "Someone else already uses this number.")
        user = db.session.get(User, req.user_id, with_for_update=True)
        old_phone = user.phone
        user.phone = phone
        req.status = "applied"
        req.applied_at = now()
        revoke_all_sessions(user.id)
        audit("user.phone.applied", "user", user.id, {"old": old_phone[-4:], "new": phone[-4:]}, actor=user)
        org = user.organisation_id
        recipients = active_users_with_role("owner", org) + active_users_with_role("admin", org)
        notify(
            recipients, "info", f"{user.name}'s phone number was changed.", actor_id=user.id, subject_user_id=user.id
        )
        purpose = "signin"
    else:
        user = active_user_by_phone(phone, lock=True)
        if user is None:
            db.session.commit()
            raise ApiError(401, "CODE_EXPIRED", "This code has expired. Ask for a new one.")

    if purpose == "invite":
        user.joined_at = now()
        user.invite_code_hash = None
        user.invite_expires = None
        audit("user.joined", "user", user.id, actor=user)
        notify(
            active_users_with_role("admin", user.organisation_id),
            "joined",
            f"{user.name} joined with their invite code.",
            actor_id=user.id,
            subject_user_id=user.id,
        )
        purpose = "signin"

    if purpose == "admin":
        if not user.has_role("admin"):
            db.session.commit()
            raise ApiError(403, "FORBIDDEN", "You are not an Admin.")
        session, token = start_session(user, "admin", admin_verified=True)
        audit("auth.signin.admin", "user", user.id, actor=user, role="admin")
        db.session.commit()
        return {"token": token, "body": signin_body(user, session)}

    if purpose == "admin_setup":
        if not user.has_role("admin") or user.pin_hash is not None:
            db.session.commit()
            raise ApiError(403, "FORBIDDEN", "PIN already set.")
        session, token = start_session(user, None, pin_setup=True)
        db.session.commit()
        return {"token": token, "body": {**signin_body(user, session), "pinSetupRequired": True}}

    # Normal sign-in
    working_roles = sorted(user.roles - {"admin"})
    if not working_roles:
        db.session.commit()
        raise ApiError(403, "ADMIN_SIGNIN_REQUIRED", "Admins sign in with their PIN.")
    active = working_roles[0] if len(working_roles) == 1 else None
    session, token = start_session(user, active)
    audit("auth.signin", "user", user.id, actor=user, role=active)
    db.session.commit()
    return {"token": token, "body": signin_body(user, session)}


def signin_body(user: User, session: Session) -> dict:
    choices = sorted(user.roles - {"admin"})
    return {
        "user": user_public(user),
        "activeRole": session.active_role,
        "roleChoices": choices if session.active_role is None and len(choices) > 1 else [],
    }


def user_public(user: User) -> dict:
    org = db.session.get(Organisation, user.organisation_id)
    return {
        "id": str(user.id),
        "organisation": {"id": str(org.id), "name": org.name},
        "name": user.name,
        "phone": user.phone,
        "roles": sorted(user.roles),
        "warehouseId": str(user.warehouse_id) if user.warehouse_id else None,
    }


# ---- Admin sign-in: PIN, then SMS code. PIN is set only after the SMS step (audit H2). ----


def admin_pin_step(phone: str, pin: str | None, browser_hash: str | None = None) -> str | None:
    user = active_user_by_phone(phone, lock=True)
    is_admin = user is not None and user.joined_at is not None and user.has_role("admin")
    if is_admin and user.pin_hash is None:
        db.session.commit()
        return issue_code(phone, "admin_setup", browser_hash)
    if pin is None:
        db.session.commit()
        if not is_admin:
            return None  # same response as the PIN-setup case; nothing sent
        raise ApiError(400, "VALIDATION", "Enter your PIN.", {"fields": [{"field": "pin", "problem": "required"}]})
    if is_admin and user.pin_locked_until and user.pin_locked_until > now():
        db.session.commit()
        raise ApiError(429, "TOO_MANY_TRIES", "PIN sign-in is locked. Try again later.")
    if not verify_secret(user.pin_hash if is_admin else None, pin):
        if is_admin:
            register_pin_failure(user)
        db.session.commit()
        raise ApiError(401, "PIN_WRONG", "That PIN is wrong.")
    user.pin_failed = 0
    db.session.commit()
    return issue_code(phone, "admin", browser_hash)


def register_pin_failure(user: User) -> None:
    user.pin_failed += 1
    if user.pin_failed >= PIN_LOCK_TRIES:
        user.pin_failed = 0
        user.pin_locked_until = now() + timedelta(minutes=PIN_LOCK_MINUTES)
        db.session.flush()
        notify_admins_security(
            f"PIN sign-in for {user.name} locked after {PIN_LOCK_TRIES} wrong PINs.",
            organisation_id=user.organisation_id,
        )


def set_first_pin(user: User, session: Session, pin: str) -> dict:
    if not (session.pin_setup_until and session.pin_setup_until > now()):
        raise ApiError(403, "PIN_REQUIRED", "Sign in again to set your PIN.")
    locked = db.session.get(User, user.id, with_for_update=True)
    if not locked.has_role("admin") or locked.pin_hash is not None:
        raise ApiError(403, "FORBIDDEN", "PIN already set.")
    locked.pin_hash = hash_secret(pin)
    session.pin_setup_until = None
    session.active_role = "admin"
    session.admin_verified_until = now() + timedelta(hours=ADMIN_VERIFIED_HOURS)
    audit("auth.pin.set", "user", user.id, role="admin")
    db.session.commit()
    return signin_body(locked, session)


def switch_role(user: User, session: Session, role: str, pin: str | None) -> dict:
    if role not in user.roles:
        raise ApiError(403, "FORBIDDEN", "You don't hold this role.")
    if role == "admin" and not (session.admin_verified_until and session.admin_verified_until > now()):
        locked = db.session.get(User, user.id, with_for_update=True)
        if locked.pin_hash is None:
            raise ApiError(403, "ADMIN_SIGNIN_REQUIRED", "Set your PIN through Admin sign-in first.")
        if locked.pin_locked_until and locked.pin_locked_until > now():
            raise ApiError(429, "TOO_MANY_TRIES", "PIN sign-in is locked. Try again later.")
        if pin is None:
            raise ApiError(403, "PIN_REQUIRED", "Enter your Admin PIN.")
        if not verify_secret(locked.pin_hash, pin):
            register_pin_failure(locked)
            db.session.commit()
            raise ApiError(401, "PIN_WRONG", "That PIN is wrong.")
        locked.pin_failed = 0
        session.admin_verified_until = now() + timedelta(hours=ADMIN_VERIFIED_HOURS)
    old = session.active_role
    session.active_role = role
    audit("auth.role.switch", "user", user.id, {"from": old, "to": role}, role=role)
    db.session.commit()
    return signin_body(user, session)


# ---- Owner PIN, asked before approving or paying a claim (audit M9, confirmed) ----

OWNER_PIN_SETUP_MINUTES = 15


def set_owner_pin(user: User, session: Session, pin: str) -> None:
    """First PIN for an Owner: only from a session started by an SMS code in the last 15 minutes."""
    locked = db.session.get(User, user.id, with_for_update=True)
    if not locked.has_role("owner"):
        raise ApiError(403, "FORBIDDEN", "Only Owners set a PIN here.")
    if locked.pin_hash is not None:
        raise ApiError(403, "FORBIDDEN", "Your PIN is already set.")
    if session.created_at < now() - timedelta(minutes=OWNER_PIN_SETUP_MINUTES):
        raise ApiError(403, "PIN_REQUIRED", "Sign in again with a new code to set your PIN.")
    locked.pin_hash = hash_secret(pin)
    audit("auth.owner_pin.set", "user", user.id, role="owner")
    db.session.commit()


def check_pin(user: User, pin: str | None) -> None:
    """Verify the person's PIN in its own transaction; wrong tries count toward the lock."""
    locked = db.session.get(User, user.id, with_for_update=True)
    if locked.pin_hash is None:
        db.session.commit()
        raise ApiError(403, "PIN_REQUIRED", "Set your PIN first.")
    if locked.pin_locked_until and locked.pin_locked_until > now():
        db.session.commit()
        raise ApiError(429, "TOO_MANY_TRIES", "Your PIN is locked. Try again later.")
    if pin is None:
        db.session.commit()
        raise ApiError(403, "PIN_REQUIRED", "Enter your PIN.")
    if not verify_secret(locked.pin_hash, pin):
        register_pin_failure(locked)
        db.session.commit()
        raise ApiError(401, "PIN_WRONG", "That PIN is wrong.")
    locked.pin_failed = 0
    db.session.commit()
