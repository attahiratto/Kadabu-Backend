# app/extensions.py
from flask import g, request
from flask_limiter import Limiter
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


db = SQLAlchemy(model_class=Base)
migrate = Migrate()


def client_ip() -> str:
    # request.remote_addr is already corrected by ProxyFix with the configured
    # number of trusted proxies, so a spoofed X-Forwarded-For can't change it (audit H7).
    return request.remote_addr or "unknown"


def user_or_ip() -> str:
    user = getattr(g, "user", None)
    return f"user:{user.id}" if user is not None else f"ip:{client_ip()}"


limiter = Limiter(key_func=user_or_ip, default_limits=["120 per minute"])
