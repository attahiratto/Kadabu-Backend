# app/rules/deciders.py
"""Who may decide what. Plain functions used by services, `can` flags and tests.

Changes from the original guide (audit C2, H1, M1, M15):
- The counter can never be the person who placed the order or recorded the handover.
- A mismatch decider can never be the counter.
- A shortage at handover (recorded by a PO) is decided by an Owner, not by that PO.
- A spot checker can't be a Manager of the warehouse being checked.
- Owners can't approve or pay their own expense claims.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol


class UserLike(Protocol):
    id: object
    is_active: bool
    warehouse_id: object

    def has_role(self, role: str) -> bool: ...


@dataclass(frozen=True)
class SessionLike:
    active_role: str | None


def _active_with(users: Iterable[UserLike], role: str) -> list[UserLike]:
    return [u for u in users if u.is_active and u.has_role(role)]


# ---- Orders ----


def trip_runners(order, users: Iterable[UserLike]) -> list:
    """Who may invoice, depart, delay, arrive: the placing PO; any active PO if the placer is gone."""
    users = list(users)
    placer = next((u for u in users if u.id == order.placed_by), None)
    if placer is not None and placer.is_active and placer.has_role("po"):
        return [placer.id]
    return [u.id for u in _active_with(users, "po")]


def can_be_counter(order, candidate: UserLike) -> bool:
    return (
        candidate.is_active
        and candidate.has_role("manager")
        and candidate.warehouse_id == order.warehouse_id
        and candidate.id != order.placed_by
        and candidate.id != getattr(order, "handover_by", None)
    )


def can_count(actor: UserLike, session: SessionLike, order) -> bool:
    return (
        order.status == "delivered"
        and session.active_role == "manager"
        and actor.id == order.counter_id
        and can_be_counter(order, actor)
    )


def short_at_handover(items) -> bool:
    return any(i.qty_handed is not None and i.qty_handed < i.qty_ordered for i in items)


def mismatch_deciders(order, items, users: Iterable[UserLike]) -> list:
    """Shortage recorded at handover -> Owners. Shortage found only after handover -> placing PO
    (or any other active PO if the placer is gone). Never the counter; for a handover shortage,
    never the person who recorded the handover either."""
    users = list(users)
    if short_at_handover(items):
        excluded = {order.counter_id, getattr(order, "handover_by", None)}
        return [u.id for u in _active_with(users, "owner") if u.id not in excluded]
    excluded = {order.counter_id}
    placer = next((u for u in users if u.id == order.placed_by), None)
    if placer is not None and placer.is_active and placer.has_role("po") and placer.id not in excluded:
        return [placer.id]
    return [u.id for u in _active_with(users, "po") if u.id not in excluded]


def can_decide_mismatch(actor: UserLike, session: SessionLike, order, items, users) -> bool:
    if order.status != "review":
        return False
    role_needed = "owner" if short_at_handover(items) else "po"
    return session.active_role == role_needed and actor.id in mismatch_deciders(order, items, users)


# ---- Stock ----


def can_decide_stock_request(actor: UserLike, session: SessionLike, req) -> bool:
    return req.status == "pending" and session.active_role == "po" and req.requested_by != actor.id


def can_spot_check(actor: UserLike, session: SessionLike, warehouse_id) -> bool:
    manages_it = actor.has_role("manager") and actor.warehouse_id == warehouse_id
    return session.active_role == "po" and not manages_it


# ---- Money ----


def can_decide_void(actor: UserLike, session: SessionLike, sale) -> bool:
    """A void asked for by a POS Manager is approved by any PO other than the person who asked."""
    return (
        sale.voided_at is None
        and sale.void_requested_at is not None
        and session.active_role == "po"
        and sale.void_requested_by != actor.id
    )


def can_decide_expense(actor: UserLike, session: SessionLike, claim) -> bool:
    return session.active_role == "owner" and claim.claimed_by != actor.id
