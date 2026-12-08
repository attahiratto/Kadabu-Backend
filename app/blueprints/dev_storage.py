# app/blueprints/dev_storage.py
"""Development only: stands in for the S3 bucket when STORAGE_BACKEND=memory.

Registered only when the memory backend is in use, which the config refuses outside
development and test. Mirrors what the bucket's signed form allows: one upload per
pending photo, the declared type, and no more than the declared size.
"""

from flask import Blueprint, Response, abort, request
from sqlalchemy import select

from ..extensions import db
from ..models import File
from ..storage import get_storage

bp = Blueprint("dev_storage", __name__)


@bp.post("/dev/uploads")
def upload():
    key = request.form.get("key", "")
    mime = request.form.get("Content-Type", "")
    up = request.files.get("file")
    f = db.session.execute(select(File).where(File.storage_key == key)).scalar_one_or_none()
    if f is None or up is None or mime != f.mime or get_storage().head(key) is not None:
        abort(403)
    data = up.read(f.bytes + 1)
    if not data or len(data) > f.bytes:
        abort(400)
    get_storage().put(key, len(data), mime, data)
    return "", 204


@bp.get("/dev/files/<path:key>")
def download(key):
    obj = get_storage().head(key)
    if obj is None or obj.data is None:
        abort(404)
    return Response(obj.data, mimetype=obj.content_type, headers={"Cache-Control": "private, max-age=600"})
