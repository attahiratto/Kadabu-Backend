# app/services/sync.py
"""Offline mode: actions recorded on a phone without network, sent later in one batch.

Each action goes through the same business rules as when it is done online, one at a time and
each in its own transaction, so one bad action never blocks the rest. The server is the judge:
an action is accepted, flagged (accepted but a PO must look, e.g. a sale with too little stock
on record) or rejected with the reason.

Safe to retry: a receipt keyed by the phone's clientRef is saved in the same transaction as the
work. The same batch sent twice records nothing twice and gets the same answers back.

Rules (confirmed with Faiz, 10 Dec 2026):
- only some actions may be done offline (KINDS); anything needing a PIN, people or phone changes,
  and sign-in need network;
- an action recorded more than 3 days ago, or in the future, is rejected;
- when an action is rejected or flagged, the person who did it and the POs are told.
"""

import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import current_app, g
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError

from ..auth.middleware import current_role
from ..auth.sessions import now
from ..errors import ApiError
from ..extensions import db
from ..models import Notification, SyncReceipt
from ..rules.permissions import allowed
from .notifications import active_users_with_role

log = logging.getLogger(__name__)

MAX_AGE = timedelta(days=3)
CLOCK_SLACK = timedelta(minutes=5)


@dataclass
class Outcome:
    """What a handler returns: the response body, the record's id, and whether a PO must look."""

    result: dict
    entity_id: object = None
    flag: str | None = None  # a short reason, set when the action was kept but needs a PO's eye


@dataclass(frozen=True)
class Kind:
    action: str  # the permission the person's current role needs, as for the online endpoint
    label: str  # for notices: "Your offline <label> was not saved"
    run: Callable  # (body, recorded_at, client_ref) -> Outcome; may raise ApiError / ValidationError


def request_hash(kind: str, recorded_at: datetime, body: dict) -> str:
    raw = json.dumps({"kind": kind, "at": recorded_at.isoformat(), "body": body}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def receipt_for(client_ref: str) -> SyncReceipt | None:
    return db.session.execute(
        select(SyncReceipt).where(SyncReceipt.user_id == g.user.id, SyncReceipt.client_ref == client_ref)
    ).scalar_one_or_none()


def receipt_out(r: SyncReceipt) -> dict:
    out = {"clientRef": r.client_ref, "status": r.status}
    res = r.result or {}
    if r.status == "rejected":
        out["error"] = res.get("error")
    else:
        out["result"] = res.get("result")
        if res.get("flag"):
            out["flag"] = res["flag"]
    return out


def _error(code: str, message: str, details: dict | None = None) -> dict:
    return {"code": code, "message": message, "details": details or {}}


def _tell(text: str, pos: bool = True, **links) -> None:
    """The person who did it (normally never notified of their own actions) and every active PO."""
    me = g.user
    db.session.add(Notification(user_id=me.id, actor_id=None, kind="sync", text=text, **links))
    for po in active_users_with_role("po") if pos else []:
        if po.id != me.id:
            db.session.add(Notification(user_id=po.id, actor_id=me.id, kind="sync", text=f"{me.name}: {text}", **links))


def _reject(item, kind_name: str, kind: Kind | None, digest: str, err: dict) -> dict:
    """Save a rejection so a retry gets the same answer, and tell the person and the POs."""
    db.session.rollback()
    r = SyncReceipt(
        user_id=g.user.id,
        client_ref=item.clientRef,
        kind=kind_name,
        request_hash=digest,
        recorded_at=item.recordedAt,
        status="rejected",
        result={"error": err},
    )
    db.session.add(r)
    label = kind.label if kind else "action"
    when = item.recordedAt.astimezone(ZoneInfo(current_app.config.get("DISPLAY_TZ", "Africa/Lagos")))
    _tell(f"Your offline {label} from {when:%d %b %H:%M} was not saved: {err['message']}")
    try:
        db.session.commit()
    except IntegrityError:  # the same item is being handled by another request right now
        db.session.rollback()
        return _replay(item, digest)
    return receipt_out(r)


def _replay(item, digest: str) -> dict:
    r = receipt_for(item.clientRef)
    if r is None:
        return {"clientRef": item.clientRef, "status": "retry", "error": _error("TRY_AGAIN", "Send this again.")}
    if r.request_hash != digest:
        return {
            "clientRef": item.clientRef,
            "status": "rejected",
            "error": _error("IDEMPOTENCY_CONFLICT", "This reference was already used for a different action."),
        }
    return receipt_out(r)


def run_item(item, kinds: dict[str, Kind]) -> dict:
    """item has clientRef, kind, recordedAt (aware datetime) and body (dict)."""
    digest = request_hash(item.kind, item.recordedAt, item.body)
    if receipt_for(item.clientRef) is not None:
        return _replay(item, digest)

    kind = kinds.get(item.kind)
    if kind is None:
        return _reject(item, item.kind, None, digest, _error("NEEDS_NETWORK", "This can only be done with network."))
    t = now()
    if item.recordedAt > t + CLOCK_SLACK:
        return _reject(
            item, item.kind, kind, digest, _error("CLOCK_AHEAD", "The phone's time is ahead. Fix the phone's clock.")
        )
    if item.recordedAt < t - MAX_AGE:
        return _reject(
            item, item.kind, kind, digest, _error("TOO_OLD", "It was recorded more than 3 days ago. Do it again.")
        )
    if not allowed(kind.action, current_role()):
        return _reject(item, item.kind, kind, digest, _error("FORBIDDEN", "You can't do this in your current role."))

    # Added first, so the work's own commit saves the receipt in the same transaction.
    receipt = SyncReceipt(
        user_id=g.user.id,
        client_ref=item.clientRef,
        kind=item.kind,
        request_hash=digest,
        recorded_at=item.recordedAt,
        status="accepted",
    )
    try:
        db.session.add(receipt)
        db.session.flush()
        out = kind.run(item.body, item.recordedAt, item.clientRef)
    except ApiError as e:
        return _reject(item, item.kind, kind, digest, _error(e.code, e.message, e.details))
    except ValidationError as e:
        fields = [
            {"field": ".".join(str(p) for p in err["loc"]), "problem": err["msg"]}
            for err in e.errors(include_url=False, include_input=False)
        ]
        return _reject(
            item, item.kind, kind, digest, _error("VALIDATION", "Some fields are missing or wrong.", {"fields": fields})
        )
    except IntegrityError as e:
        db.session.rollback()
        if getattr(getattr(e.orig, "diag", None), "constraint_name", None) == "sync_receipts_user_ref":
            return _replay(item, digest)
        log.warning("sync_integrity_error", extra={"kind": item.kind})
        return {"clientRef": item.clientRef, "status": "retry", "error": _error("TRY_AGAIN", "Send this again.")}
    except OperationalError:
        db.session.rollback()
        log.warning("sync_busy", extra={"kind": item.kind})
        return {"clientRef": item.clientRef, "status": "retry", "error": _error("TRY_AGAIN", "Send this again.")}

    # The work is saved (with the receipt). Now fill in the answer for retries.
    db.session.add(receipt)  # back in the session if the handler rolled back (e.g. a sale already saved)
    receipt.status = "flagged" if out.flag else "accepted"
    receipt.entity_id = out.entity_id
    receipt.result = {"result": out.result, "flag": out.flag}
    if out.flag:  # the handler has already told the POs, with a link to the record
        _tell(f"Your offline {kind.label} was saved, but a PO will check it: {out.flag}", pos=False)
    db.session.commit()
    return receipt_out(receipt)


def run_batch(items, kinds: dict[str, Kind]) -> list[dict]:
    seen = set()
    results = []
    for item in items:
        if item.clientRef in seen:
            raise ApiError(400, "VALIDATION", "Each action in a batch needs its own clientRef.")
        seen.add(item.clientRef)
    for item in items:
        results.append(run_item(item, kinds))
    return results


def entity_for(client_ref: str, kind: str):
    """The record an earlier offline action created (lets a later action refer to it)."""
    r = receipt_for(client_ref)
    if r is None or r.kind != kind or r.status == "rejected" or r.entity_id is None:
        return None
    return r.entity_id
