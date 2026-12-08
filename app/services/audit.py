# app/services/audit.py
from flask import g

from ..extensions import db
from ..models import AuditLog


def audit(action: str, entity: str, entity_id, data: dict | None = None, actor=None, role=None) -> None:
    """One row per state-changing request, written in the same transaction as the change."""
    actor = actor if actor is not None else getattr(g, "user", None)
    session = getattr(g, "session", None)
    db.session.add(
        AuditLog(
            organisation_id=actor.organisation_id if actor is not None else None,  # else filled in on save
            actor_id=actor.id if actor is not None else None,
            actor_role=role or (session.active_role if session is not None else None),
            action=action,
            entity=entity,
            entity_id=str(entity_id),
            data=data,
        )
    )
