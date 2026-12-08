# app/logging_setup.py
"""Structured JSON logs with a request ID on every line; phone numbers masked."""

import json
import logging
import re
import sys
import uuid

from flask import g, has_request_context, request

PHONE_RE = re.compile(r"\+?\d[\d ]{8,}\d")


def mask_phone(value: str) -> str:
    return PHONE_RE.sub(lambda m: m.group(0)[:4] + "****" + m.group(0)[-2:], value)


class JsonFormatter(logging.Formatter):
    RESERVED = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        out = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": mask_phone(record.getMessage()),
        }
        if has_request_context():
            out["request_id"] = getattr(g, "request_id", None)
            out["path"] = request.path
            user = getattr(g, "user", None)
            if user is not None:
                out["user_id"] = str(user.id)
        for k, v in vars(record).items():
            if k not in self.RESERVED and not k.startswith("_"):
                out[k] = mask_phone(v) if isinstance(v, str) else v
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def init_logging(app) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO if app.config["APP_ENV"] != "test" else logging.WARNING)

    @app.before_request
    def _request_id():
        incoming = request.headers.get("X-Request-ID", "")
        g.request_id = incoming if re.fullmatch(r"[A-Za-z0-9-]{8,64}", incoming) else uuid.uuid4().hex

    @app.after_request
    def _echo_request_id(resp):
        resp.headers["X-Request-ID"] = getattr(g, "request_id", "")
        return resp
