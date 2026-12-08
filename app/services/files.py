# app/services/files.py
"""Photo uploads. One photo belongs to one record, and access follows that record (audit H4)."""

import uuid

from flask import g
from sqlalchemy import select

from ..auth.middleware import current_role
from ..auth.sessions import now
from ..errors import ApiError
from ..extensions import db
from ..models import File
from ..rules.permissions import allowed as role_allows
from ..storage import get_storage

MAX_BYTES = 8 * 1024 * 1024
ALLOWED_MIME = {"image/jpeg", "image/png", "image/webp"}
# Which active role may upload each kind of photo.
UPLOAD_ROLES = {"invoice": {"po"}, "damage": {"manager"}, "receipt": {"po"}, "stock": {"manager"}}


def create_upload(kind: str, mime: str, size: int) -> dict:
    if current_role() not in UPLOAD_ROLES[kind]:
        raise ApiError(403, "FORBIDDEN", "You can't upload this kind of photo in your current role.")
    if mime not in ALLOWED_MIME or not (0 < size <= MAX_BYTES):
        raise ApiError(400, "VALIDATION", "Photos must be JPEG, PNG or WebP and at most 8 MB.")
    key = f"{g.user.organisation_id}/{kind}/{uuid.uuid4()}"
    f = File(storage_key=key, kind=kind, mime=mime, bytes=size, uploaded_by=g.user.id)
    db.session.add(f)
    db.session.commit()
    return {"fileId": str(f.id), "upload": get_storage().presign_upload(key, mime, size)}


def attach(
    file_id: uuid.UUID | None, kind: str, entity: str, entity_id: uuid.UUID, required: bool = True
) -> File | None:
    """Link an uploaded photo to its record, inside the caller's transaction."""
    if file_id is None:
        if required:
            raise ApiError(400, "VALIDATION", "Add a photo.", {"fields": [{"field": "fileId", "problem": "required"}]})
        return None
    f = db.session.execute(select(File).where(File.id == file_id).with_for_update()).scalar_one_or_none()
    problem = None
    if f is None or f.uploaded_by != g.user.id:
        problem = "Photo not found."
    elif f.kind != kind:
        problem = f"This photo was uploaded as {f.kind}, not {kind}."
    elif f.attached_at is not None:
        problem = "This photo is already used on another record."
    else:
        stored = get_storage().head(f.storage_key)
        if stored is None:
            problem = "The photo hasn't finished uploading."
        elif stored.size != f.bytes or stored.content_type != f.mime or stored.size > MAX_BYTES:
            problem = "The uploaded photo doesn't match what was declared."
    if problem:
        raise ApiError(400, "VALIDATION", problem, {"fields": [{"field": "fileId", "problem": problem}]})
    f.entity, f.entity_id, f.attached_at = entity, entity_id, now()
    return f


def file_out(f: File) -> dict:
    return {"id": str(f.id), "kind": f.kind, "at": f.created_at.isoformat(), "url": f"/api/v1/files/{f.id}"}


def download_url(file_id: uuid.UUID) -> str:
    """Signed 10-minute link, only for someone who may see the linked record. Deny by default."""
    f = db.session.get(File, file_id)
    if f is None:
        raise ApiError(404, "NOT_FOUND", "Photo not found.")
    allowed = False
    if f.attached_at is None:
        allowed = f.uploaded_by == g.user.id
    elif f.entity == "order" and role_allows("orders.read", current_role()):
        from .orders import load_order

        try:
            load_order(str(f.entity_id))
            allowed = True
        except ApiError:
            allowed = False
    elif f.entity == "stock_request" and role_allows("stock_requests.read", current_role()):
        from .stock_requests import load_request

        try:
            load_request(str(f.entity_id))
            allowed = True
        except ApiError:
            allowed = False
    elif f.entity == "expense_claim":
        allowed = _may_see_claim_receipt(f.entity_id)
    if not allowed:
        raise ApiError(404, "NOT_FOUND", "Photo not found.")
    return get_storage().presign_download(f.storage_key)


def _may_see_claim_receipt(claim_id) -> bool:
    """The claimant, an Owner, or (for a claim on an order) anyone who can see that order."""
    from ..models import ExpenseClaim

    claim = db.session.get(ExpenseClaim, claim_id)
    if claim is None or claim.organisation_id != g.user.organisation_id:
        return False
    role = current_role()
    if (role == "po" and claim.claimed_by == g.user.id) or role == "owner":
        return True
    if claim.order_id is not None and role_allows("orders.read", role):
        from .orders import load_order

        try:
            load_order(str(claim.order_id))
            return True
        except ApiError:
            return False
    return False
