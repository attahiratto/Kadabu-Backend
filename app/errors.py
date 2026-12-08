# app/errors.py
"""ApiError and the JSON error format: {"error": {"code", "message", "details"}}."""

import logging

from flask import jsonify
from flask_limiter.errors import RateLimitExceeded
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError, OperationalError
from werkzeug.exceptions import HTTPException

log = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def error_response(status: int, code: str, message: str, details: dict | None = None):
    return jsonify({"error": {"code": code, "message": message, "details": details or {}}}), status


def register_error_handlers(app):
    from .extensions import db

    @app.errorhandler(ApiError)
    def _api_error(e: ApiError):
        db.session.rollback()  # a refused action leaves nothing half-done (anything meant to stay is committed first)
        return error_response(e.status, e.code, e.message, e.details)

    @app.errorhandler(ValidationError)
    def _validation(e: ValidationError):
        fields = [
            {"field": ".".join(str(p) for p in err["loc"]), "problem": err["msg"]}
            for err in e.errors(include_url=False, include_input=False)
        ]
        return error_response(400, "VALIDATION", "Some fields are missing or wrong.", {"fields": fields})

    @app.errorhandler(RateLimitExceeded)
    def _rate_limited(e):
        return error_response(429, "TOO_MANY_TRIES", "Too many tries. Wait a few minutes and try again.")

    @app.errorhandler(IntegrityError)
    def _integrity(e: IntegrityError):
        # A constraint fired that a service check should have caught first. Never leak SQL.
        db.session.rollback()
        log.warning("integrity_error", extra={"constraint": getattr(e.orig.diag, "constraint_name", None)})
        return error_response(409, "STALE_STATE", "This record changed. Refresh and try again.")

    @app.errorhandler(OperationalError)
    def _operational(e: OperationalError):
        db.session.rollback()
        code = getattr(e.orig, "sqlstate", None)
        if code in {"40P01", "40001", "55P03", "57014"}:  # deadlock, serialization, lock timeout, statement timeout
            return error_response(409, "BUSY", "The system is busy. Try again.")
        log.exception("database_error")
        return error_response(503, "UNAVAILABLE", "The service is unavailable. Try again shortly.")

    @app.errorhandler(HTTPException)
    def _http(e: HTTPException):
        codes = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 413: "TOO_LARGE", 415: "VALIDATION"}
        return error_response(e.code or 500, codes.get(e.code, "ERROR"), e.description or "Error")

    @app.errorhandler(Exception)
    def _unexpected(e: Exception):
        db.session.rollback()
        log.exception("unhandled_error")
        return error_response(500, "SERVER_ERROR", "Something went wrong. Try again.")
