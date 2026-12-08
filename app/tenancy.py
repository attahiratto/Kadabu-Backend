# app/tenancy.py
"""Which organisation a new record belongs to.

Every top-level record carries organisation_id. When code doesn't set it, it is filled
in just before saving: the signed-in user's organisation, or, outside a request
(seed, CLI, jobs), the only active organisation. If several organisations ever exist,
code without a signed-in user must set organisation_id itself, or saving fails.
"""

from flask import g, has_app_context
from sqlalchemy import event, select
from sqlalchemy.orm import Session as SASession

from .models import Organisation


class NoOrganisationContext(RuntimeError):
    pass


def default_organisation_id(session):
    ids = (
        session.connection()
        .execute(select(Organisation.id).where(Organisation.archived_at.is_(None)).limit(2))
        .scalars()
        .all()
    )
    if len(ids) != 1:
        raise NoOrganisationContext("Set organisation_id explicitly: there isn't exactly one active organisation.")
    return ids[0]


def current_organisation_id(session=None):
    user = getattr(g, "user", None) if has_app_context() else None
    if user is not None:
        return user.organisation_id
    from .extensions import db

    return default_organisation_id(session or db.session)


@event.listens_for(SASession, "before_flush")
def _fill_organisation(session, flush_context, instances):
    missing = [o for o in session.new if hasattr(o, "organisation_id") and o.organisation_id is None]
    if missing:
        org_id = current_organisation_id(session)
        for o in missing:
            o.organisation_id = org_id
