# app/services/stock_requests.py
"""Stock requests: a Manager asks for a stock change, a PO (not the requester) decides.

pending -> approved | rejected | cancelled

- loss: one product, packs written off, photo required.
- count: the real count for products recounted; only lines that differ are kept.
Stock changes only on approve, through move_stock(), with requested_by and approved_by.
A pending request older than 7 days is cancelled, and a pending count request is cancelled
when a later count fix or spot check for the same warehouse and product is applied, so an
old correction can't be applied twice.
"""

import uuid
from datetime import timedelta

from flask import g
from sqlalchemy import select, text, update

from ..auth.middleware import current_role
from ..auth.sessions import now
from ..errors import ApiError
from ..extensions import db
from ..models import File, Product, StockLevel, StockRequest, StockRequestLine, User, Warehouse
from ..rules import deciders
from ..rules.deciders import SessionLike
from .audit import audit
from .files import attach, file_out
from .notifications import active_users_with_role, mark_done, notify
from .paging import next_cursor, paged
from .stock import Movement, levels_at, move_stock

LOSS_REASONS = ("Damaged in store", "Expired", "Missing")
COUNT_REASONS = ("Miscount at last delivery", "Found extra stock", "Stock missing")
EXPIRES_AFTER = timedelta(days=7)


# ---------- helpers ----------


def session_like() -> SessionLike:
    return SessionLike(active_role=current_role())


def levels(warehouse_id, product_ids) -> dict:
    rows = db.session.execute(
        select(StockLevel.product_id, StockLevel.packs).where(
            StockLevel.warehouse_id == warehouse_id, StockLevel.product_id.in_(list(product_ids))
        )
    ).all()
    found = dict(rows)
    return {p: found.get(p, 0) for p in product_ids}


def org_products(product_ids) -> dict:
    rows = db.session.execute(
        select(Product).where(Product.id.in_(list(product_ids)), Product.organisation_id == g.user.organisation_id)
    ).scalars()
    return {p.id: p for p in rows}


def lines_of(req: StockRequest) -> list[StockRequestLine]:
    return list(
        db.session.execute(
            select(StockRequestLine).where(StockRequestLine.request_id == req.id).order_by(StockRequestLine.product_id)
        ).scalars()
    )


def deciding_pos(req: StockRequest) -> list[User]:
    return [u for u in active_users_with_role("po") if u.id != req.requested_by]


def expire_old() -> None:
    """Cancel pending requests older than 7 days (checked on every read and decision)."""
    db.session.execute(
        update(StockRequest)
        .where(
            StockRequest.organisation_id == g.user.organisation_id,
            StockRequest.status == "pending",
            StockRequest.created_at < now() - EXPIRES_AFTER,
        )
        .values(status="cancelled", decided_at=now(), decision_note="Expired after 7 days.")
    )


def cancel_superseded(warehouse_id, product_ids, except_id=None) -> list[uuid.UUID]:
    """A count fix or spot check was applied: older pending count requests for those products are void."""
    if not product_ids:
        return []
    q = (
        select(StockRequest.id)
        .join(StockRequestLine, StockRequestLine.request_id == StockRequest.id)
        .where(
            StockRequest.warehouse_id == warehouse_id,
            StockRequest.kind == "count",
            StockRequest.status == "pending",
            StockRequestLine.product_id.in_(list(product_ids)),
        )
        .distinct()
    )
    if except_id is not None:
        q = q.where(StockRequest.id != except_id)
    ids = list(db.session.execute(q).scalars())
    if ids:
        db.session.execute(
            update(StockRequest)
            .where(StockRequest.id.in_(ids), StockRequest.status == "pending")
            .values(status="cancelled", decided_at=now(), decision_note="Replaced by a later stock correction.")
        )
        for rid in ids:
            mark_done("Replaced", stock_request_id=rid)
    return ids


def load_request(ref: str, lock: bool = False) -> StockRequest:
    """By UUID or SR number, in the caller's organisation; Managers only see their warehouse (else 404)."""
    q = select(StockRequest).where(StockRequest.organisation_id == g.user.organisation_id)
    try:
        q = q.where(StockRequest.id == uuid.UUID(ref))
    except ValueError:
        q = q.where(StockRequest.number == ref.upper())
    if lock:
        q = q.with_for_update()
    req = db.session.execute(q).scalar_one_or_none()
    if req is None or (current_role() == "manager" and req.warehouse_id != g.user.warehouse_id):
        raise ApiError(404, "NOT_FOUND", "Stock request not found.")
    return req


def _new_number() -> str:
    n = db.session.execute(text("SELECT nextval('stock_request_number_seq')")).scalar_one()
    return f"SR-{n:04d}"


def _own_warehouse() -> Warehouse:
    wh = db.session.get(Warehouse, g.user.warehouse_id) if g.user.warehouse_id else None
    if wh is None or wh.archived_at is not None:
        raise ApiError(400, "VALIDATION", "You need an active warehouse to ask for a stock change.")
    return wh


# ---------- actions ----------


def create_loss(product_id, packs: int, reason: str, note, file_id) -> StockRequest:
    wh = _own_warehouse()
    if file_id is None:
        raise ApiError(
            400, "VALIDATION", "Add a photo of the damage.", {"fields": [{"field": "fileId", "problem": "required"}]}
        )
    if product_id not in org_products([product_id]):
        raise ApiError(400, "VALIDATION", "Product not found.")
    system = levels(wh.id, [product_id])[product_id]
    if not 1 <= packs <= system:
        raise ApiError(
            400,
            "VALIDATION",
            f"You can write off between 1 and {system} packs." if system else "There is no stock of this product.",
            {"available": system},
        )
    req = StockRequest(
        number=_new_number(), warehouse_id=wh.id, kind="loss", reason=reason, note=note, requested_by=g.user.id
    )
    db.session.add(req)
    db.session.flush()
    db.session.add(StockRequestLine(request_id=req.id, product_id=product_id, system_packs=system, delta=-packs))
    req.file_id = attach(file_id, "damage", "stock_request", req.id).id
    name = db.session.get(Product, product_id).name
    notify(
        deciding_pos(req),
        "stock",
        f"{g.user.name} reported {packs} packs of {name} lost at {wh.name} ({reason}). Approve or reject.",
        stock_request_id=req.id,
    )
    audit("stock_request.create", "stock", req.id, {"number": req.number, "kind": "loss", "packs": packs})
    db.session.commit()
    return req


def create_count(lines, reason: str, note: str, file_id, at=None) -> StockRequest:
    """at: when the count was really done (offline); the system figures are taken as of then."""
    wh = _own_warehouse()
    counted = {line.productId: line.counted for line in lines}
    if len(counted) != len(lines):
        raise ApiError(400, "VALIDATION", "Each product can appear only once.")
    if len(org_products(counted)) != len(counted):
        raise ApiError(400, "VALIDATION", "Product not found.")
    system = levels_at(wh.id, counted, at)
    diffs = {p: c - system[p] for p, c in counted.items() if c != system[p]}
    if not diffs:
        raise ApiError(409, "NOTHING_CHANGED", "Your count matches the stock. Nothing to change.")
    req = StockRequest(
        number=_new_number(), warehouse_id=wh.id, kind="count", reason=reason, note=note, requested_by=g.user.id
    )
    db.session.add(req)
    db.session.flush()
    db.session.add_all(
        StockRequestLine(request_id=req.id, product_id=p, system_packs=system[p], delta=d) for p, d in diffs.items()
    )
    if file_id is not None:
        req.file_id = attach(file_id, "stock", "stock_request", req.id).id
    notify(
        deciding_pos(req),
        "stock",
        f"{g.user.name} reported a count difference on {len(diffs)} product(s) at {wh.name} ({reason}). "
        "Approve or reject.",
        stock_request_id=req.id,
    )
    audit("stock_request.create", "stock", req.id, {"number": req.number, "kind": "count", "lines": len(diffs)})
    db.session.commit()
    return req


def decide(ref: str, approve: bool, note) -> StockRequest:
    expire_old()
    db.session.commit()  # the expiry stands even if this decision is refused
    req = load_request(ref, lock=True)
    if req.status != "pending":
        raise ApiError(
            409, "STALE_STATE", "This request has already been dealt with. Refresh to see it.", {"status": req.status}
        )
    if not deciders.can_decide_stock_request(g.user, session_like(), req):
        raise ApiError(403, "NOT_YOUR_DECISION", "Another PO has to decide a request you made.")
    lines = lines_of(req)
    req.decided_by, req.decided_at, req.decision_note = g.user.id, now(), note
    if approve:
        kind = "loss" if req.kind == "loss" else "count_fix"
        move_stock(
            [
                Movement(
                    req.warehouse_id,
                    line.product_id,
                    line.delta,
                    kind,
                    reason=req.reason,
                    links={"stock_request_id": req.id},
                    requested_by=req.requested_by,
                    approved_by=g.user.id,
                )
                for line in lines
            ]
        )
        req.status = "approved"
        if req.kind == "count":
            cancel_superseded(req.warehouse_id, [line.product_id for line in lines], except_id=req.id)
    else:
        req.status = "rejected"
    outcome = "Approved" if approve else "Rejected"
    mark_done(outcome, stock_request_id=req.id)
    requester = db.session.get(User, req.requested_by)
    notify(
        [requester] if requester and requester.removed_at is None else [],
        "stock",
        f"{g.user.name} {outcome.lower()} your stock request {req.number}." + (f" Note: {note}" if note else ""),
        stock_request_id=req.id,
    )
    audit(f"stock_request.{outcome.lower()}", "stock", req.id, {"number": req.number})
    db.session.commit()
    return req


# ---------- reading ----------


def request_out(req: StockRequest) -> dict:
    lines = lines_of(req)
    names = dict(
        db.session.execute(select(Product.id, Product.name).where(Product.id.in_([x.product_id for x in lines]))).all()
    )
    people = dict(
        db.session.execute(
            select(User.id, User.name).where(User.id.in_([x for x in (req.requested_by, req.decided_by) if x]))
        ).all()
    )
    wh = db.session.get(Warehouse, req.warehouse_id)

    def person(uid):
        return {"id": str(uid), "name": people.get(uid)} if uid else None

    return {
        "id": str(req.id),
        "number": req.number,
        "kind": req.kind,
        "status": req.status,
        "warehouse": {"id": str(wh.id), "name": wh.name},
        "reason": req.reason,
        "note": req.note,
        "lines": [
            {
                "productId": str(x.product_id),
                "product": names.get(x.product_id),
                "systemPacks": x.system_packs,
                "delta": x.delta,
            }
            for x in lines
        ],
        "photo": file_out(db.session.get(File, req.file_id)) if req.file_id else None,
        "requestedBy": person(req.requested_by),
        "decidedBy": person(req.decided_by),
        "decidedAt": req.decided_at.isoformat() if req.decided_at else None,
        "decisionNote": req.decision_note,
        "createdAt": req.created_at.isoformat(),
        "can": {"decide": deciders.can_decide_stock_request(g.user, session_like(), req)},
    }


def list_requests(status, warehouse_id, limit: int, cursor) -> dict:
    expire_old()
    db.session.commit()
    q = select(StockRequest).where(StockRequest.organisation_id == g.user.organisation_id)
    if current_role() == "manager":
        q = q.where(StockRequest.warehouse_id == g.user.warehouse_id)
    if status:
        q = q.where(StockRequest.status == status)
    if warehouse_id:
        q = q.where(StockRequest.warehouse_id == warehouse_id)
    q = paged(q, StockRequest, cursor)
    rows = list(db.session.execute(q.limit(limit + 1)).scalars())
    more = len(rows) > limit
    rows = rows[:limit]
    return {"items": [request_out(r) for r in rows], "nextCursor": next_cursor(rows[-1]) if more and rows else None}
