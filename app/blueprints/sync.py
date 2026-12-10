# app/blueprints/sync.py
"""POST /sync: the phone sends the actions it recorded while offline (see services/sync.py).

Each kind maps to the same service call and the same request body as its online endpoint, plus
what that endpoint takes from the URL (the order, the spot check).
"""

import json
import uuid
from typing import Annotated, Any

from flask import Blueprint, g, jsonify
from pydantic import AwareDatetime, Field, StringConstraints

from ..auth.middleware import current_role
from ..auth.sessions import now
from ..errors import ApiError
from ..extensions import limiter
from ..schemas.base import Strict, parse
from ..services import expenses as exp
from ..services import orders as orders_svc
from ..services import sales as sales_svc
from ..services import spot_checks as checks
from ..services import stock_requests as requests_svc
from ..services import sync
from ..services.sync import Kind, Outcome
from .orders import Arrive, Count
from .sales import Claim, ClientRef, MakeSale
from .stock_requests import CountRequest, LossRequest, StartCheck

bp = Blueprint("sync", __name__)

OrderRef = Annotated[str, StringConstraints(min_length=1, max_length=60)]


class SyncItem(Strict):
    clientRef: ClientRef
    kind: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    recordedAt: AwareDatetime
    body: dict[str, Any]


class SyncBatch(Strict):
    items: list[SyncItem] = Field(min_length=1, max_length=50)


class OfflineArrive(Arrive):
    order: OrderRef


class OfflineCount(Count):
    order: OrderRef


class OfflineApply(Strict):
    checkId: uuid.UUID | None = None
    checkRef: ClientRef | None = None  # the clientRef of a spot check counted offline in an earlier item


def as_model(model, body: dict):
    return model.model_validate_json(json.dumps(body))


def _sale(body, at, ref) -> Outcome:
    if body.get("clientRef", ref) != ref:
        raise ApiError(400, "VALIDATION", "The sale's clientRef must match the action's clientRef.")
    b = as_model(MakeSale, {**body, "clientRef": ref})
    sale, _ = sales_svc.make_sale(b, recorded_at=at)
    short = getattr(sale, "shortfall", {})
    flag = None
    if short:
        flag = "Too little stock on record: " + ", ".join(f"{name} {n} packs short" for name, n in short.values())
    return Outcome(sales_svc.sale_out(sale), sale.id, flag)


def _arrive(body, at, ref) -> Outcome:
    b = as_model(OfflineArrive, body)
    order = orders_svc.arrive(b.order, b.items, b.counterId)
    return Outcome(orders_svc.order_detail(order), order.id)


def _count(body, at, ref) -> Outcome:
    b = as_model(OfflineCount, body)
    order = orders_svc.count(b.order, b.items, b.reason, b.note, b.fileId)
    return Outcome(orders_svc.order_detail(order), order.id)


def _loss(body, at, ref) -> Outcome:
    b = as_model(LossRequest, {"kind": "loss", **body})
    req = requests_svc.create_loss(b.productId, b.packs, b.reason, b.note, b.fileId)
    return Outcome(requests_svc.request_out(req), req.id)


def _stock_count(body, at, ref) -> Outcome:
    b = as_model(CountRequest, {"kind": "count", **body})
    req = requests_svc.create_count(b.items, b.reason, b.note, b.fileId, at=at)
    return Outcome(requests_svc.request_out(req), req.id)


def _spot_check(body, at, ref) -> Outcome:
    b = as_model(StartCheck, body)
    check = checks.start(b.warehouseId, b.items, at=at)
    return Outcome(checks.check_out(check), check.id)


def _spot_check_apply(body, at, ref) -> Outcome:
    b = as_model(OfflineApply, body)
    if (b.checkId is None) == (b.checkRef is None):
        raise ApiError(400, "VALIDATION", "Give either checkId or checkRef.")
    check_id = b.checkId or sync.entity_for(b.checkRef, "spot_check")
    if check_id is None:
        raise ApiError(404, "NOT_FOUND", "That spot check was not saved, so it can't be applied.")
    check = checks.apply(check_id, at=at)
    return Outcome(checks.check_out(check), check.id)


def _expense(body, at, ref) -> Outcome:
    b = as_model(Claim, body)
    claim = exp.create(b.typeId, b.amount, b.orderId, b.note, b.fileId)
    return Outcome(exp.claim_out(claim), claim.id)


# What may be done offline (confirmed with Faiz, 10 Dec 2026). Everything else needs network.
KINDS: dict[str, Kind] = {
    "sale": Kind("sales.make", "sale", _sale),
    "order_arrive": Kind("orders.trip", "handover", _arrive),
    "order_count": Kind("orders.count", "delivery count", _count),
    "loss": Kind("stock_requests.create", "loss report", _loss),
    "stock_count": Kind("stock_requests.create", "stock count", _stock_count),
    "spot_check": Kind("spot_checks.run", "spot check", _spot_check),
    "spot_check_apply": Kind("spot_checks.run", "spot check", _spot_check_apply),
    "expense": Kind("expenses.claim", "expense claim", _expense),
}


@bp.post("/sync")
@limiter.limit("60 per minute")
def sync_batch():
    if g.user is None:
        raise ApiError(401, "NOT_SIGNED_IN", "Please sign in.")
    if current_role() is None:
        raise ApiError(403, "ROLE_REQUIRED", "Choose how you are working today.")
    b = parse(SyncBatch)
    results = sync.run_batch(b.items, KINDS)
    return jsonify({"results": results, "serverTime": now().isoformat()})
