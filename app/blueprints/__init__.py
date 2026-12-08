# app/blueprints/__init__.py
from flask import Blueprint

API_PREFIX = "/api/v1"


def register_blueprints(app) -> None:
    from .auth import bp as auth_bp
    from .health import bp as health_bp
    from .notifications import bp as notifications_bp
    from .orders import bp as orders_bp
    from .sales import bp as sales_bp
    from .setup import bp as setup_bp
    from .stock import bp as stock_bp
    from .stock_requests import bp as stock_requests_bp
    from .users import bp as users_bp

    app.register_blueprint(health_bp)
    api = Blueprint("api", __name__, url_prefix=API_PREFIX)
    for bp in (auth_bp, users_bp, setup_bp, stock_bp, stock_requests_bp, orders_bp, sales_bp, notifications_bp):
        api.register_blueprint(bp)
    app.register_blueprint(api)
