# app/security.py
"""Same-origin check for state-changing requests (CSRF, audit M17) and security headers."""

from flask import request

from .errors import ApiError

UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def init_security(app) -> None:
    allowed_origin = app.config["APP_ORIGIN"].rstrip("/")

    @app.before_request
    def _same_origin_and_json():
        if request.method not in UNSAFE:
            return
        origin = request.headers.get("Origin")
        # Browsers send Origin on every cross-site POST. A request without Origin
        # cannot carry a victim's cookie from another site, so it is not a CSRF risk.
        if origin is not None and origin.rstrip("/") != allowed_origin:
            raise ApiError(403, "FORBIDDEN", "Request refused.")
        # JSON only: HTML forms cannot send application/json without a CORS preflight.
        # The development photo upload (memory storage only) takes the bucket's form format.
        dev_upload = request.path == "/api/v1/dev/uploads" and app.config.get("STORAGE_BACKEND") == "memory"
        if request.content_length and not request.is_json and not dev_upload:
            raise ApiError(415, "VALIDATION", "Send JSON.")

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Cache-Control", "no-store")
        resp.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        if app.config["SESSION_COOKIE_SECURE"]:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/") == allowed_origin:
            resp.headers["Access-Control-Allow-Origin"] = allowed_origin
            resp.headers["Access-Control-Allow-Credentials"] = "true"
            resp.headers["Vary"] = "Origin"
            if request.method == "OPTIONS":
                resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PATCH, DELETE"
                resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Request-ID"
                resp.headers["Access-Control-Max-Age"] = "600"
        return resp
