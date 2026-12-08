# app/blueprints/app_state.py
from flask import Blueprint, jsonify

from ..auth.middleware import signed_in
from ..services import app_state

bp = Blueprint("app_state", __name__)


@bp.get("/app/state")
@signed_in
def state():
    """Everything the signed-in person may see, in the app's own data shape (see the service)."""
    from ..auth.middleware import current_role
    from ..errors import ApiError

    if current_role() is None:
        raise ApiError(403, "ROLE_REQUIRED", "Choose how you are working today.")
    return jsonify(app_state.build())
