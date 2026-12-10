# app/services/files.py
"""Photo uploads. One photo belongs to one record, and access follows that record (audit H4)."""

import uuid

from flask import g
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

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


def create_upload(kind: str, mime: str, size: int, client_ref: str | None = None) -> tuple[dict, bool]:
    """Returns (upload slot, created). With client_ref, a retry gets the same slot back (offline photos)."""
    if current_role() not in UPLOAD_ROLES[kind]:
        raise ApiError(403, "FORBIDDEN", "You can't upload this kind of photo in your current role.")
    if mime not in ALLOWED_MIME or not (0 < size <= MAX_BYTES):
        raise ApiError(400, "VALIDATION", "Photos must be JPEG, PNG or WebP and at most 8 MB.")
    if client_ref is not None:
        earlier = _earlier_upload(client_ref)
        if earlier is not None:
            if (earlier.kind, earlier.mime, earlier.bytes) != (kind, mime, size):
                raise ApiError(409, "IDEMPOTENCY_CONFLICT", "This photo reference was already used for another photo.")
            return _slot(earlier), False
    key = f"{g.user.organisation_id}/{kind}/{uuid.uuid4()}"
    f = File(storage_key=key, kind=kind, mime=mime, bytes=size, uploaded_by=g.user.id, client_ref=client_ref)
    db.session.add(f)
    try:
        db.session.commit()
    except IntegrityError as e:
        db.session.rollback()
        earlier = _earlier_upload(client_ref) if client_ref else None
        if earlier is None or getattr(getattr(e.orig, "diag", None), "constraint_name", None) != "files_client_ref":
            raise
        return _slot(earlier), False
    return _slot(f), True


def _earlier_upload(client_ref: str) -> File | None:
    return db.session.execute(
        select(File).where(File.uploaded_by == g.user.id, File.client_ref == client_ref)
    ).scalar_one_or_none()


def _slot(f: File) -> dict:
    """Already attached: no new upload link is needed (the photo is in use)."""
    out = {"fileId": str(f.id), "upload": None}
    if f.attached_at is None:
        out["upload"] = get_storage().presign_upload(f.storage_key, f.mime, f.bytes)
    return out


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
