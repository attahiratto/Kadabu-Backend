# app/models/organisations.py
"""The top-level container. Every person and record belongs to one organisation.

Today there is exactly one, Kadabu. The level exists so the owner's other businesses
can be added later without restructuring the data.
"""

import uuid
from datetime import datetime

from sqlalchemy import Text
from sqlalchemy.orm import Mapped, mapped_column

from ..extensions import db
from ._types import now_col, ts, uuid_pk

DEFAULT_ORGANISATION_SLUG = "kadabu"


class Organisation(db.Model):
    __tablename__ = "organisations"
    id: Mapped[uuid.UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = now_col()
    archived_at: Mapped[datetime | None] = ts()
