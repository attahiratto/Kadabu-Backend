# app/auth/middleware.py
from functools import wraps

from flask import current_app, g, request

from ..errors import ApiError
from ..rules.permissions import allowed
from .sessions import load_session, now


def init_auth(app) -> None:
    @app.before_request
    def _load_user():
        g.user = None
        g.session = None
        if request.endpoint in (None, "health.health"):
            return
        found = load_session(request.cookies.get(current_app.config["SESSION_COOKIE_NAME"]))
        if found:
            g.session, g.user = found


def current_role() -> str | None:
    return g.session.active_role if g.session else None


def requires(action: str):
    """Check the permissions table against the session's active role."""

    def deco(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            if g.user is None:
                raise ApiError(401, "NOT_SIGNED_IN", "Please sign in.")
            role = current_role()
            if role is None:
                raise ApiError(403, "ROLE_REQUIRED", "Choose how you are working today.")
            if not allowed(action, role):
                raise ApiError(403, "FORBIDDEN", "You can't do this in your current role.")
            if role == "admin" and not (g.session.admin_verified_until and g.session.admin_verified_until > now()):
                raise ApiError(403, "PIN_REQUIRED", "Enter your Admin PIN again.")
            return fn(*args, **kwargs)

        return inner

    return deco


def signed_in(fn):
    @wraps(fn)
    def inner(*args, **kwargs):
        if g.user is None:
            raise ApiError(401, "NOT_SIGNED_IN", "Please sign in.")
        return fn(*args, **kwargs)

    return inner
