# app/blueprints/orders.py
"""Thin views: validate input, call the service, return JSON."""

import uuid
from typing import Annotated, Literal

from flask import Blueprint, jsonify, redirect, request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from ..auth.middleware import requires
from ..extensions import db
from ..schemas.base import HasPhone, Name, Packs, ShortText, Strict, parse
from ..services import files as files_svc
from ..services import orders as svc

bp = Blueprint("orders", __name__)

DelayReason = Literal["Heavy traffic", "Truck breakdown", "Checkpoint or police stop", "Bad road or weather", "Other"]
ShortReason = Literal["Damaged in transit", "Short-shipped by supplier", "Missing on arrival", "Other"]
Reason = Annotated[str, StringConstraints(min_length=1, max_length=300)]


class Line(Strict):
    productId: uuid.UUID
    qty: Annotated[int, Field(gt=0, le=1_000_000)]


class NewDriver(HasPhone):
    name: Name


class PlaceOrder(Strict):
    warehouseId: uuid.UUID
    driverId: uuid.UUID | None = None
    newDriver: NewDriver | None = None
    items: list[Line] = Field(min_length=1, max_length=50)
    note: ShortText | None = None
    eta: AwareDatetime | None = None


class FileRef(Strict):
    fileId: uuid.UUID


class Depart(Strict):
    eta: AwareDatetime | None = None


class Delay(Strict):
    reason: DelayReason
    eta: AwareDatetime | None = None
    note: ShortText | None = None


class HandedLine(Strict):
    productId: uuid.UUID
    handed: Packs


class Arrive(Strict):
    items: list[HandedLine] = Field(min_length=1, max_length=50)
    counterId: uuid.UUID


class CountedLine(Strict):
    productId: uuid.UUID
    counted: Packs


class Count(Strict):
    items: list[CountedLine] = Field(min_length=1, max_length=50)
    reason: ShortReason | None = None
    note: ShortText | None = None
    fileId: uuid.UUID | None = None


class Review(Strict):
    decision: Literal["accept", "recount"]
    note: ShortText | None = None


class Cancel(Strict):
    reason: Reason


class Counter(Strict):
    counterId: uuid.UUID


class ListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["assigned", "invoiced", "in_transit", "delivered", "review", "received", "cancelled"] | None = None
    warehouse_id: uuid.UUID | None = None
    placed_by: uuid.UUID | None = None
    needs_me: bool = False
    cursor: str | None = Field(default=None, max_length=100)
    limit: int = Field(default=30, ge=1, le=100)


class Upload(Strict):
    kind: Literal["invoice", "damage", "receipt", "stock"]
    mime: Literal["image/jpeg", "image/png", "image/webp"]
    bytes: Annotated[int, Field(gt=0, le=files_svc.MAX_BYTES)]
    clientRef: Annotated[str, StringConstraints(min_length=8, max_length=80, pattern=r"^[A-Za-z0-9._:-]+$")] | None = (
        None
    )


def detail(order):
    return jsonify(svc.order_detail(order))


# ---- Drivers ----


@bp.get("/drivers")
@requires("drivers.manage")
def list_drivers():
    return jsonify({"items": svc.drivers()})


@bp.post("/drivers")
@requires("drivers.manage")
def add_driver():
    body = parse(NewDriver)
    d = svc.upsert_driver(body.name, body.phone)
    db.session.commit()
    return jsonify({"id": str(d.id), "name": d.name, "phone": d.phone}), 201


# ---- Orders ----


@bp.get("/orders")
@requires("orders.read")
def list_orders():
    q = ListQuery.model_validate(request.args.to_dict())
    return jsonify(svc.list_orders(q.status, q.warehouse_id, q.placed_by, q.needs_me, q.cursor, q.limit))


@bp.post("/orders")
@requires("orders.place")
def place_order():
    b = parse(PlaceOrder)
    order = svc.place(b.warehouseId, b.driverId, b.newDriver, b.items, b.note, b.eta)
    return jsonify(svc.order_detail(order)), 201


@bp.get("/orders/<ref>")
@requires("orders.read")
def get_order(ref):
    return detail(svc.load_order(ref))


@bp.get("/orders/<ref>/counters")
@requires("orders.trip")
def counters(ref):
    return jsonify({"items": svc.candidate_counters(svc.load_order(ref))})


@bp.post("/orders/<ref>/invoice")
@requires("orders.trip")
def invoice(ref):
    return detail(svc.upload_invoice(ref, parse(FileRef).fileId))


@bp.post("/orders/<ref>/depart")
@requires("orders.trip")
def depart(ref):
    return detail(svc.depart(ref, parse(Depart).eta))


@bp.post("/orders/<ref>/delay")
@requires("orders.trip")
def delay(ref):
    b = parse(Delay)
    return detail(svc.report_delay(ref, b.reason, b.eta, b.note))


@bp.post("/orders/<ref>/arrive")
@requires("orders.trip")
def arrive(ref):
    b = parse(Arrive)
    return detail(svc.arrive(ref, b.items, b.counterId))


@bp.post("/orders/<ref>/count")
@requires("orders.count")
def count(ref):
    b = parse(Count)
    return detail(svc.count(ref, b.items, b.reason, b.note, b.fileId))


@bp.post("/orders/<ref>/review")
@requires("orders.decide_mismatch")
def review(ref):
    b = parse(Review)
    return detail(svc.review(ref, b.decision, b.note))


@bp.post("/orders/<ref>/cancel")
@requires("orders.trip")
def cancel(ref):
    return detail(svc.cancel(ref, parse(Cancel).reason))


@bp.post("/orders/<ref>/counter")
@requires("orders.trip")
def change_counter(ref):
    return detail(svc.change_counter(ref, parse(Counter).counterId))


# ---- Files ----


@bp.post("/uploads")
@requires("files.upload")
def upload():
    b = parse(Upload)
    slot, created = files_svc.create_upload(b.kind, b.mime, b.bytes, b.clientRef)
    return jsonify(slot), 201 if created else 200


@bp.get("/files/<uuid:file_id>")
@requires("files.read")
def get_file(file_id):
    url = files_svc.download_url(file_id)
    if request.args.get("redirect") == "1":  # for <img src>: the session cookie goes along, the link expires
        resp = redirect(url, code=302)
        resp.headers["Cache-Control"] = "private, max-age=300"
        return resp
    return jsonify({"url": url, "expiresInSeconds": 600})


class Message(Strict):
    text: Annotated[str, StringConstraints(min_length=1, max_length=1000)]


@bp.post("/orders/<ref>/messages")
@requires("orders.read")
def message(ref):
    return detail(svc.post_message(ref, parse(Message).text))
