# app/auth/otp.py
"""Sign-in codes: 6 digits, 5 minutes, 5 wrong tries per code, 10 wrong tries per phone per day.

With 4 digits and only per-code limits an attacker gets ~14% per day on any account
(audit C1). Now: 1,000,000 codes and at most 10 guesses a day = 0.001% per day.
"""

from datetime import timedelta

from flask import current_app
from sqlalchemy import func, select, update

from ..errors import ApiError
from ..extensions import db
from ..models import OtpCode
from ..sms import send_sms
from .hashing import hash_secret, new_numeric_code, same, verify_secret
from .sessions import now

CODE_DIGITS = 6
CODE_MINUTES = 5
TRIES_PER_CODE = 5
DAILY_FAILURE_CAP = 10


def issue_code(phone: str, purpose: str) -> None:
    """Supersede any earlier unused code (only the newest is valid), store the hash, send by SMS."""
    t = now()
    db.session.execute(update(OtpCode).where(OtpCode.phone == phone, OtpCode.used_at.is_(None)).values(used_at=t))
    code = new_numeric_code(CODE_DIGITS)
    db.session.add(
        OtpCode(
            phone=phone, purpose=purpose, code_hash=hash_secret(code), expires_at=t + timedelta(minutes=CODE_MINUTES)
        )
    )
    db.session.commit()  # commit before the SMS job can run
    send_sms(phone, f"Your Kadabu code is {code}. It expires in {CODE_MINUTES} minutes. Never share it.")


def failures_today(phone: str) -> int:
    since = now() - timedelta(hours=24)
    return db.session.execute(
        select(func.coalesce(func.sum(OtpCode.attempts), 0)).where(OtpCode.phone == phone, OtpCode.created_at > since)
    ).scalar_one()


def verify_code(phone: str, code: str) -> OtpCode:
    """Returns the matched code row (marked used) or raises. Commits failed attempts."""
    # Lock the phone's newest code so parallel guesses can't all read the same attempt count (audit H7).
    row = db.session.execute(
        select(OtpCode)
        .where(OtpCode.phone == phone, OtpCode.used_at.is_(None))
        .order_by(OtpCode.created_at.desc())
        .limit(1)
        .with_for_update()
    ).scalar_one_or_none()
    failures = failures_today(phone)
    if failures >= DAILY_FAILURE_CAP:
        db.session.rollback()
        raise ApiError(429, "TOO_MANY_TRIES", "Too many wrong codes today. Ask your Admin for help.")
    if row is None or row.expires_at <= now() or row.attempts >= TRIES_PER_CODE:
        db.session.rollback()
        raise ApiError(401, "CODE_EXPIRED", "This code has expired. Ask for a new one.")

    dev_code = current_app.config.get("OTP_DEV_CODE")
    dev_ok = bool(dev_code) and current_app.extensions["kadabu_config"].dev_shortcuts_allowed and same(code, dev_code)
    if not (dev_ok or verify_secret(row.code_hash, code)):
        row.attempts += 1
        db.session.commit()
        if failures + 1 == DAILY_FAILURE_CAP:
            from ..services.notifications import notify_admins_security

            notify_admins_security(f"Sign-in locked for 24 hours after {DAILY_FAILURE_CAP} wrong codes.", phone)
        raise ApiError(401, "CODE_WRONG", "That code is wrong. Check the SMS and try again.")
    row.used_at = now()
    return row
