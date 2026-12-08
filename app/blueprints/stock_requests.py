# app/blueprints/stock_requests.py
"""Stock requests, spot checks and the stock differences report. Thin views over the services."""

import uuid
from typing import Annotated, Literal

from flask import Blueprint, jsonify, request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from ..auth.middleware import requires
from ..schemas.base import Packs, ShortText, Strict, parse
from ..services import reports
from ..services import spot_checks as checks
from ..services import stock_requests as svc

bp = Blueprint("stock_requests", __name__)

LossReason = Literal["Damaged in store", "Expired", "Missing"]
CountReason = Literal["Miscount at last delivery", "Found extra stock", "Stock missing"]
Note = Annotated[str, StringConstraints(min_length=1, max_length=500)]


class LossRequest(Strict):
    kind: Literal["loss"]
    productId: uuid.UUID
    packs: Annotated[int, Field(gt=0, le=1_000_000)]
    reason: LossReason
    note: ShortText | None = None
    fileId: uuid.UUID | None = None


class CountedLine(Strict):
    productId: uuid.UUID
    counted: Packs


class CountRequest(Strict):
    kind: Literal["count"]
    items: list[CountedLine] = Field(min_length=1, max_length=100)
    reason: CountReason
    note: Note
    fileId: uuid.UUID | None = None


class Decide(Strict):
    approve: bool
    note: ShortText | None = None


class StartCheck(Strict):
    warehouseId: uuid.UUID
    items: list[CountedLine] = Field(min_length=1, max_length=200)


class ListQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["pending", "approved", "rejected", "cancelled"] | None = None
    warehouse_id: uuid.UUID | None = None
    cursor: Annotated[str, StringConstraints(max_length=80)] | None = None
    limit: int = Field(default=30, ge=1, le=100)


class ChecksQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse_id: uuid.UUID | None = None
    cursor: Annotated[str, StringConstraints(max_length=80)] | None = None
    limit: int = Field(default=30, ge=1, le=100)


class DiffQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: int = Field(default=30, ge=1, le=366)


# ---- Stock requests ----


@bp.post("/stock-requests")
@requires("stock_requests.create")
def create_request():
    kind = (request.get_json(silent=True) or {}).get("kind") if request.is_json else None
    if kind == "count":
        b = parse(CountRequest)
        req = svc.create_count(b.items, b.reason, b.note, b.fileId)
    else:
        b = parse(LossRequest)
        req = svc.create_loss(b.productId, b.packs, b.reason, b.note, b.fileId)
    return jsonify(svc.request_out(req)), 201


@bp.get("/stock-requests")
@requires("stock_requests.read")
def list_requests():
    q = ListQuery.model_validate(request.args.to_dict())
    return jsonify(svc.list_requests(q.status, q.warehouse_id, q.limit, q.cursor))


@bp.get("/stock-requests/<ref>")
@requires("stock_requests.read")
def get_request(ref):
    return jsonify(svc.request_out(svc.load_request(ref)))


@bp.post("/stock-requests/<ref>/decide")
@requires("stock_requests.decide")
def decide(ref):
    b = parse(Decide)
    return jsonify(svc.request_out(svc.decide(ref, b.approve, b.note)))


# ---- Spot checks ----


@bp.post("/spot-checks")
@requires("spot_checks.run")
def start_check():
    b = parse(StartCheck)
    return jsonify(checks.check_out(checks.start(b.warehouseId, b.items))), 201


@bp.post("/spot-checks/<uuid:check_id>/apply")
@requires("spot_checks.run")
def apply_check(check_id):
    return jsonify(checks.check_out(checks.apply(check_id)))


@bp.get("/spot-checks")
@requires("spot_checks.read")
def list_checks():
    q = ChecksQuery.model_validate(request.args.to_dict())
    return jsonify(checks.list_checks(q.warehouse_id, q.limit, q.cursor))


@bp.get("/spot-checks/<uuid:check_id>")
@requires("spot_checks.read")
def get_check(check_id):
    return jsonify(checks.check_out(checks.load_check(check_id)))


# ---- Reports ----


@bp.get("/reports/stock-differences")
@requires("reports.stock_differences")
def stock_differences():
    q = DiffQuery.model_validate(request.args.to_dict())
    return jsonify(reports.stock_differences(q.days))


class RangeQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    from_: AwareDatetime | None = Field(default=None, alias="from")
    to: AwareDatetime | None = None


@bp.get("/reports/overview")
@requires("reports.owner")
def overview():
    return jsonify(reports.overview())


@bp.get("/reports/sales")
@requires("reports.owner")
def sales_report():
    q = RangeQuery.model_validate(request.args.to_dict())
    return jsonify(reports.sales_report(q.from_, q.to))
