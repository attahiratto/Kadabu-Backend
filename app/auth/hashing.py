# app/auth/hashing.py
"""Argon2id for short secrets (PINs, SMS codes, invite codes); SHA-256 for random session tokens.

Short secrets need a slow, salted hash because they can be guessed offline.
A 32-byte random token cannot be guessed, so a fast unsalted SHA-256 is safe and,
unlike Argon2, can be looked up by index (audit H5).
"""

import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

# Lighter than the library default (64 MiB) so public sign-in endpoints can't be used
# to exhaust server memory; still well above OWASP's minimum for Argon2id.
_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_DUMMY = _hasher.hash("timing-equaliser")

INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def hash_secret(value: str) -> str:
    return _hasher.hash(value)


def verify_secret(stored: str | None, value: str) -> bool:
    """Constant-ish time: runs a dummy verify when nothing is stored."""
    try:
        return _hasher.verify(stored or _DUMMY, value) and stored is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def new_numeric_code(digits: int = 6) -> str:
    return "".join(secrets.choice("0123456789") for _ in range(digits))


def new_invite_code(length: int = 6) -> str:
    return "".join(secrets.choice(INVITE_ALPHABET) for _ in range(length))


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())
