# app/__init__.py
from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import Config
from .errors import register_error_handlers
from .extensions import db, limiter, migrate
from .logging_setup import init_logging
from .security import init_security


def create_app(overrides: dict | None = None) -> Flask:
    config = Config(overrides)
    config.validate()

    app = Flask(__name__)
    app.config.from_mapping(config.as_flask_dict())
    app.extensions["kadabu_config"] = config
    if config.TRUSTED_PROXIES:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=config.TRUSTED_PROXIES, x_proto=config.TRUSTED_PROXIES)

    init_logging(app)
    init_security(app)
    db.init_app(app)
    migrate.init_app(app, db)
    from . import models, tenancy  # noqa: F401  (register tables and the organisation hook)
    from .auth.middleware import init_auth

    init_auth(app)  # before the limiter, so per-user limits know who is calling
    limiter.init_app(app)
    register_error_handlers(app)

    from .push import register_push_hooks

    register_push_hooks(app, db)

    from .blueprints import register_blueprints

    register_blueprints(app)

    from .cli import register_cli

    register_cli(app)
    return app
