# app/services/expenses.py
"""Expense claims: a PO claims money back; an Owner (not the claimant) approves, rejects, pays.

pending -> approved -> reimbursed
pending -> rejected

Approving and paying need the Owner's PIN (confirmed rule: SIM swap fraud is common).
"""

import uuid

from flask import g
from sqlalchemy import func, select

from ..auth.middleware import current_role
from ..auth.service import check_pin
from ..auth.sessions import now
from ..errors import ApiError
from ..extensions import db
from ..models import ExpenseClaim, ExpenseType, File, Order, OrderEvent, User
from ..rules import deciders
from ..rules.deciders import SessionLike
from .audit import audit
from .files import attach, file_out
from .notifications import active_users_with_role, mark_done, notify
from .paging import next_cursor, paged


def naira(n: int) -> str:
    return f"₦{n:,}"


def session_like() -> SessionLike:
    return SessionLike(active_role=current_role())


def load_claim(claim_id: uuid.UUID, lock: bool = False) -> ExpenseClaim:
    """In the caller's organisation; a PO sees only their own claims (else 404)."""
    q = select(ExpenseClaim).where(ExpenseClaim.id == claim_id, ExpenseClaim.organisation_id == g.user.organisation_id)
    if lock:
        q = q.with_for_update()
    claim = db.session.execute(q).scalar_one_or_none()
    if claim is None or (current_role() == "po" and claim.claimed_by != g.user.id):
        raise ApiError(404, "NOT_FOUND", "Claim not found.")
    return claim


def create(type_id, amount: int, order_id, note, file_id) -> ExpenseClaim:
    et = db.session.get(ExpenseType, type_id)
    if et is None or et.archived_at is not None or et.organisation_id != g.user.organisation_id:
        raise ApiError(400, "VALIDATION", "Choose an active expense type.")
    order = None
    if order_id is not None:
        order = db.session.get(Order, order_id)
        if order is None or order.organisation_id != g.user.organisation_id:
            raise ApiError(400, "VALIDATION", "Order not found.")
    claim = ExpenseClaim(type_id=et.id, amount_naira=amount, claimed_by=g.user.id, order_id=order_id, note=note)
    db.session.add(claim)
    db.session.flush()
    if file_id is not None:
        claim.file_id = attach(file_id, "receipt", "expense_claim", claim.id).id
    if order is not None:
        db.session.add(
            OrderEvent(
                order_id=order.id,
                actor_id=g.user.id,
                type="expense",
                text=f"{g.user.name} claimed {naira(amount)} for {et.name}.",
                file_id=claim.file_id,
                data={"expense_id": str(claim.id)},
            )
        )
    on = f" on {order.number}" if order else ""
    notify(
        active_users_with_role("owner"),
        "expense",
        f"{g.user.name} claimed {naira(amount)} for {et.name}{on}. Approve or reject.",
        expense_id=claim.id,
        order_id=order.id if order else None,
    )
    audit("expense.claim", "expense_claim", claim.id, {"amount": amount, "type": et.name})
    db.session.commit()
    return claim


def _decide(claim_id, expected: str, action: str, note, pin) -> ExpenseClaim:
    if action in ("approve", "pay"):
        check_pin(g.user, pin)  # commits its own failure count before anything else happens
    claim = load_claim(claim_id, lock=True)
    if claim.status != expected:
        raise ApiError(409, "STALE_STATE", "This claim has moved on. Refresh to see it.", {"status": claim.status})
    if not deciders.can_decide_expense(g.user, session_like(), claim):
        raise ApiError(403, "NOT_YOUR_DECISION", "Another Owner has to decide your own claim.")
    t = now()
    if action == "pay":
        claim.status, claim.paid_by, claim.paid_at = "reimbursed", g.user.id, t
        label, verb = "Paid", "paid"
    else:
        claim.status = "approved" if action == "approve" else "rejected"
        claim.decided_by, claim.decided_at, claim.decision_note = g.user.id, t, note
        label, verb = ("Approved", "approved") if action == "approve" else ("Rejected", "rejected")
    mark_done(label, user_ids=[u.id for u in active_users_with_role("owner")], expense_id=claim.id)
    claimant = db.session.get(User, claim.claimed_by)
    notify(
        [claimant] if claimant and claimant.removed_at is None else [],
        "expense",
        f"{g.user.name} {verb} your claim of {naira(claim.amount_naira)}." + (f" Note: {note}" if note else ""),
        expense_id=claim.id,
    )
    audit(f"expense.{action}", "expense_claim", claim.id, {"amount": claim.amount_naira, "note": note})
    db.session.commit()
    return claim


def approve(claim_id, note, pin) -> ExpenseClaim:
    return _decide(claim_id, "pending", "approve", note, pin)


def reject(claim_id, note) -> ExpenseClaim:
    return _decide(claim_id, "pending", "reject", note, None)


def pay(claim_id, pin) -> ExpenseClaim:
    return _decide(claim_id, "approved", "pay", None, pin)


# ---------- reading ----------


def claim_out(claim: ExpenseClaim) -> dict:
    et = db.session.get(ExpenseType, claim.type_id)
    names = dict(
        db.session.execute(
            select(User.id, User.name).where(
                User.id.in_([x for x in (claim.claimed_by, claim.decided_by, claim.paid_by) if x])
            )
        ).all()
    )
    order = db.session.get(Order, claim.order_id) if claim.order_id else None

    def person(uid):
        return {"id": str(uid), "name": names.get(uid)} if uid else None

    def iso(v):
        return v.isoformat() if v else None

    s = session_like()
    return {
        "id": str(claim.id),
        "type": {"id": str(et.id), "name": et.name},
        "amount": claim.amount_naira,
        "status": claim.status,
        "order": {"id": str(order.id), "number": order.number} if order else None,
        "note": claim.note,
        "receipt": file_out(db.session.get(File, claim.file_id)) if claim.file_id else None,
        "claimedBy": person(claim.claimed_by),
        "createdAt": iso(claim.created_at),
        "decidedBy": person(claim.decided_by),
        "decidedAt": iso(claim.decided_at),
        "decisionNote": claim.decision_note,
        "paidBy": person(claim.paid_by),
        "paidAt": iso(claim.paid_at),
        "can": {
            "approve": claim.status == "pending" and deciders.can_decide_expense(g.user, s, claim),
            "reject": claim.status == "pending" and deciders.can_decide_expense(g.user, s, claim),
            "pay": claim.status == "approved" and deciders.can_decide_expense(g.user, s, claim),
        },
    }


def list_claims(status, claimed_by, from_, to, cursor, limit) -> dict:
    q = select(ExpenseClaim).where(ExpenseClaim.organisation_id == g.user.organisation_id)
    if current_role() == "po":
        q = q.where(ExpenseClaim.claimed_by == g.user.id)
    elif claimed_by:
        q = q.where(ExpenseClaim.claimed_by == claimed_by)
    if status:
        q = q.where(ExpenseClaim.status == status)
    if from_:
        q = q.where(ExpenseClaim.created_at >= from_)
    if to:
        q = q.where(ExpenseClaim.created_at < to)
    rows = list(db.session.execute(paged(q, ExpenseClaim, cursor).limit(limit + 1)).scalars())
    more = len(rows) > limit
    rows = rows[:limit]
    return {"items": [claim_out(c) for c in rows], "nextCursor": next_cursor(rows[-1]) if more and rows else None}


def report(from_, to) -> dict:
    """Totals by type and by order for approved and paid claims; pending shown separately."""
    base = [ExpenseClaim.organisation_id == g.user.organisation_id]
    if from_:
        base.append(ExpenseClaim.created_at >= from_)
    if to:
        base.append(ExpenseClaim.created_at < to)
    counted = [*base, ExpenseClaim.status.in_(("approved", "reimbursed"))]
    by_type = db.session.execute(
        select(ExpenseType.name, func.sum(ExpenseClaim.amount_naira), func.count())
        .join(ExpenseType, ExpenseType.id == ExpenseClaim.type_id)
        .where(*counted)
        .group_by(ExpenseType.name)
        .order_by(ExpenseType.name)
    ).all()
    by_order = db.session.execute(
        select(Order.number, func.sum(ExpenseClaim.amount_naira), func.count())
        .join(Order, Order.id == ExpenseClaim.order_id)
        .where(*counted)
        .group_by(Order.number)
        .order_by(Order.number)
    ).all()
    pending = db.session.execute(
        select(func.coalesce(func.sum(ExpenseClaim.amount_naira), 0)).where(*base, ExpenseClaim.status == "pending")
    ).scalar_one()
    unpaid = db.session.execute(
        select(func.coalesce(func.sum(ExpenseClaim.amount_naira), 0)).where(*base, ExpenseClaim.status == "approved")
    ).scalar_one()
    return {
        "byType": [{"type": n, "total": int(t), "claims": c} for n, t, c in by_type],
        "byOrder": [{"order": n, "total": int(t), "claims": c} for n, t, c in by_order],
        "total": sum(int(t) for _, t, _ in by_type),
        "pending": int(pending),
        "approvedNotPaid": int(unpaid),
    }
