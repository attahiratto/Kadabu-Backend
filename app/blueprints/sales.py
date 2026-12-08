# app/blueprints/sales.py
"""Point of sale and expense claims. Thin views over the services."""

import uuid
from typing import Annotated, Literal

from flask import Blueprint, jsonify, request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ..auth.middleware import requires
from ..extensions import limiter
from ..phones import PhoneError, normalise_phone
from ..schemas.base import Name, ShortText, Strict, parse
from ..services import expenses as exp
from ..services import sales as svc

bp = Blueprint("sales", __name__)

Amount = Annotated[int, Field(gt=0, le=10_000_000_000)]
ClientRef = Annotated[str, StringConstraints(min_length=8, max_length=80, pattern=r"^[A-Za-z0-9._:-]+$")]
Method = Literal["cash", "transfer", "card"]
Reason = Annotated[str, StringConstraints(min_length=1, max_length=300)]
Pin = Annotated[str, StringConstraints(pattern=r"^\d{4,6}$")]
Cursor = Annotated[str, StringConstraints(max_length=80)]


class NewCustomer(Strict):
    name: Name
    phone: Annotated[str, StringConstraints(min_length=4, max_length=30)] | None = None

    @field_validator("phone")
    @classmethod
    def _phone(cls, v):
        if v is None:
            return v
        try:
            return normalise_phone(v)
        except PhoneError as e:
            raise ValueError(str(e)) from e


class SaleLine(Strict):
    productId: uuid.UUID
    qty: Annotated[int, Field(gt=0, le=100_000)]


class Payment(Strict):
    amount: Amount
    method: Method


class MakeSale(Strict):
    clientRef: ClientRef
    customerId: uuid.UUID | None = None
    newCustomer: NewCustomer | None = None
    items: list[SaleLine] = Field(min_length=1, max_length=50)
    payMode: Literal["full", "deposit", "later"]
    payment: Payment | None = None
    total: int | None = None  # ignored: the server computes the total


class TakePayment(Strict):
    clientRef: ClientRef
    amount: Amount
    method: Method


class VoidRequest(Strict):
    reason: Reason


class VoidDecision(Strict):
    approve: bool
    note: ShortText | None = None


class SalesQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    warehouse_id: uuid.UUID | None = None
    from_: AwareDatetime | None = Field(default=None, alias="from")
    to: AwareDatetime | None = None
    cursor: Cursor | None = None
    limit: int = Field(default=30, ge=1, le=100)


class WarehouseQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    warehouse_id: uuid.UUID | None = None


class CustomerQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: Annotated[str, StringConstraints(max_length=60)] | None = None


class Claim(Strict):
    typeId: uuid.UUID
    amount: Amount
    orderId: uuid.UUID | None = None
    note: ShortText | None = None
    fileId: uuid.UUID | None = None


class Approve(Strict):
    pin: Pin | None = None
    note: ShortText | None = None


class Reject(Strict):
    note: ShortText | None = None


class Pay(Strict):
    pin: Pin | None = None


class ClaimsQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    status: Literal["pending", "approved", "rejected", "reimbursed"] | None = None
    claimed_by: uuid.UUID | None = None
    from_: AwareDatetime | None = Field(default=None, alias="from")
    to: AwareDatetime | None = None
    cursor: Cursor | None = None
    limit: int = Field(default=30, ge=1, le=100)


class RangeQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    from_: AwareDatetime | None = Field(default=None, alias="from")
    to: AwareDatetime | None = None


def args(model):
    return model.model_validate(request.args.to_dict())


# ---- Customers ----


@bp.get("/customers")
@requires("customers.manage")
def customers():
    return jsonify({"items": svc.search_customers(args(CustomerQuery).q)})


@bp.post("/customers")
@requires("customers.manage")
def add_customer():
    b = parse(NewCustomer)
    return jsonify(svc.customer_out(svc.add_customer(b.name, b.phone))), 201


# ---- Sales ----


@bp.post("/sales")
@requires("sales.make")
def make_sale():
    sale, created = svc.make_sale(parse(MakeSale))
    return jsonify(svc.sale_out(sale)), 201 if created else 200


@bp.get("/sales")
@requires("sales.read")
def list_sales():
    q = args(SalesQuery)
    return jsonify(svc.list_sales(q.warehouse_id, q.from_, q.to, q.cursor, q.limit))


@bp.get("/sales/owed")
@requires("sales.read")
def owed():
    return jsonify(svc.owed(args(WarehouseQuery).warehouse_id))


@bp.get("/sales/void-requests")
@requires("sales.void_decide")
def void_requests():
    return jsonify(svc.pending_voids())


@bp.get("/sales/<ref>")
@requires("sales.read")
def get_sale(ref):
    return jsonify(svc.sale_out(svc.load_sale(ref)))


@bp.get("/sales/<ref>/receipt")
@requires("sales.read")
def receipt(ref):
    return jsonify(svc.sale_out(svc.load_sale(ref)))


@bp.post("/sales/<ref>/payments")
@requires("sales.make")
def take_payment(ref):
    sale, created = svc.take_payment(ref, parse(TakePayment))
    return jsonify(svc.sale_out(sale)), 201 if created else 200


@bp.post("/sales/<ref>/void-request")
@requires("sales.make")
def void_request(ref):
    return jsonify(svc.sale_out(svc.request_void(ref, parse(VoidRequest).reason)))


@bp.post("/sales/<ref>/void")
@requires("sales.void_decide")
def void(ref):
    b = parse(VoidDecision)
    return jsonify(svc.sale_out(svc.decide_void(ref, b.approve, b.note)))


@bp.get("/reports/sales-today")
@requires("reports.owner")
def sales_today():
    return jsonify(svc.sales_today())


# ---- Expense claims ----


@bp.post("/expenses")
@requires("expenses.claim")
def claim():
    b = parse(Claim)
    return jsonify(exp.claim_out(exp.create(b.typeId, b.amount, b.orderId, b.note, b.fileId))), 201


@bp.get("/expenses")
@requires("expenses.read")
def list_claims():
    q = args(ClaimsQuery)
    return jsonify(exp.list_claims(q.status, q.claimed_by, q.from_, q.to, q.cursor, q.limit))


@bp.get("/expenses/<uuid:claim_id>")
@requires("expenses.read")
def get_claim(claim_id):
    return jsonify(exp.claim_out(exp.load_claim(claim_id)))


@bp.post("/expenses/<uuid:claim_id>/approve")
@requires("expenses.decide")
@limiter.limit("10 per 15 minutes")
def approve(claim_id):
    b = parse(Approve)
    return jsonify(exp.claim_out(exp.approve(claim_id, b.note, b.pin)))


@bp.post("/expenses/<uuid:claim_id>/reject")
@requires("expenses.decide")
def reject(claim_id):
    return jsonify(exp.claim_out(exp.reject(claim_id, parse(Reject).note)))


@bp.post("/expenses/<uuid:claim_id>/pay")
@requires("expenses.decide")
@limiter.limit("10 per 15 minutes")
def pay(claim_id):
    return jsonify(exp.claim_out(exp.pay(claim_id, parse(Pay).pin)))


@bp.get("/reports/expenses")
@requires("reports.owner")
def expenses_report():
    q = args(RangeQuery)
    return jsonify(exp.report(q.from_, q.to))
