# app/blueprints/health.py
import redis
from flask import Blueprint, current_app, jsonify
from sqlalchemy import text

from ..extensions import db, limiter

bp = Blueprint("health", __name__)


@bp.get("/health")
@limiter.exempt
def health():
    checks = {}
    try:
        db.session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:  # noqa: BLE001
        db.session.rollback()
        checks["database"] = "down"
    url = current_app.config["REDIS_URL"]
    if url:
        try:
            redis.Redis.from_url(url, socket_timeout=1).ping()
            checks["redis"] = "ok"
        except Exception:  # noqa: BLE001
            checks["redis"] = "down"
    healthy = all(v == "ok" for v in checks.values())
    body = {"status": "ok" if healthy else "degraded", "version": current_app.config["VERSION"], "checks": checks}
    return jsonify(body), 200 if healthy else 503
