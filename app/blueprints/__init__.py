# app/blueprints/__init__.py
from flask import Blueprint

API_PREFIX = "/api/v1"


def register_blueprints(app) -> None:
    from .health import bp as health_bp

    app.register_blueprint(health_bp)
    api = Blueprint("api", __name__, url_prefix=API_PREFIX)
    app.register_blueprint(api)
