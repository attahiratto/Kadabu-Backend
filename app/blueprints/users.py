# app/blueprints/users.py
import uuid
from typing import Literal

from flask import Blueprint, g, jsonify
from pydantic import Field, field_validator
from sqlalchemy import select

from ..auth.middleware import requires
from ..extensions import db
from ..models import User, UserChangeRequest
from ..phones import PhoneError, normalise_phone
from ..schemas.base import HasPhone, Name, Strict, parse
from ..services import users as svc

bp = Blueprint("users", __name__)
Role = Literal["admin", "owner", "po", "manager", "pos"]


class CreateUser(HasPhone):
    name: Name
    roles: list[Role] = Field(min_length=1, max_length=5)
    warehouseId: uuid.UUID | None = None


class PatchUser(Strict):
    name: Name | None = None
    phone: str | None = None
    roles: list[Role] | None = Field(default=None, min_length=1, max_length=5)
    warehouseId: uuid.UUID | None = None

    @field_validator("phone")
    @classmethod
    def _phone(cls, v):
        if v is None:
            return v
        try:
            return normalise_phone(v)
        except PhoneError as e:
            raise ValueError(str(e)) from e


class Decide(Strict):
    approve: bool


@bp.get("/users")
@requires("people.manage")
def list_users():
    rows = db.session.execute(
        select(User)
        .where(User.organisation_id == g.user.organisation_id, User.removed_at.is_(None))
        .order_by(User.name)
    ).scalars()
    return jsonify({"items": [svc.user_out(u) for u in rows]})


@bp.post("/users")
@requires("people.manage")
def create_user():
    body = parse(CreateUser)
    out = svc.create_user(body.name, body.phone, set(body.roles), body.warehouseId)
    return jsonify({**out, "user": svc.user_out(out["user"])}), 201


@bp.patch("/users/<uuid:user_id>")
@requires("people.manage")
def patch_user(user_id):
    body = parse(PatchUser)
    sent = body.model_fields_set
    out = svc.update_user(
        user_id,
        name=body.name,
        phone=body.phone,
        roles=set(body.roles) if body.roles is not None else None,
        warehouse_id=body.warehouseId if "warehouseId" in sent else ...,
    )
    return jsonify({**out, "user": svc.user_out(out["user"])})


@bp.delete("/users/<uuid:user_id>")
@requires("people.manage")
def delete_user(user_id):
    svc.remove_user(user_id)
    return jsonify({"ok": True})


@bp.post("/users/<uuid:user_id>/invite-code")
@requires("people.manage")
def invite_code(user_id):
    return jsonify({"inviteCode": svc.new_invite_code_for(user_id)})


@bp.get("/user-changes")
@requires("user_changes.decide")
def list_changes():
    rows = db.session.execute(
        select(UserChangeRequest)
        .join(User, User.id == UserChangeRequest.user_id)
        .where(User.organisation_id == g.user.organisation_id, UserChangeRequest.status == "pending")
        .order_by(UserChangeRequest.created_at)
    ).scalars()
    return jsonify(
        {
            "items": [
                {
                    "id": str(r.id),
                    "userId": str(r.user_id),
                    "kind": r.kind,
                    "newPhone": r.new_phone,
                    "requestedBy": str(r.requested_by),
                    "createdAt": r.created_at.isoformat(),
                }
                for r in rows
            ]
        }
    )


@bp.post("/user-changes/<uuid:request_id>/decide")
@requires("user_changes.decide")
def decide_change(request_id):
    body = parse(Decide)
    req = svc.decide_change(request_id, body.approve)
    return jsonify({"id": str(req.id), "status": req.status})
