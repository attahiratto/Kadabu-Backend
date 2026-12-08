# app/services/paging.py
"""Newest-first keyset paging on (created_at, id). Cursors are URL-safe: microseconds since 1970 + id."""

import uuid
from datetime import UTC, datetime, timedelta

from ..errors import ApiError

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def paged(q, model, cursor: str | None):
    if cursor:
        try:
            us_s, id_s = cursor.split("_", 1)
            c_ts, c_id = EPOCH + timedelta(microseconds=int(us_s)), uuid.UUID(id_s)
        except (ValueError, OverflowError) as e:
            raise ApiError(400, "VALIDATION", "Bad cursor.") from e
        q = q.where((model.created_at < c_ts) | ((model.created_at == c_ts) & (model.id < c_id)))
    return q.order_by(model.created_at.desc(), model.id.desc())


def next_cursor(row) -> str:
    return f"{(row.created_at - EPOCH) // timedelta(microseconds=1)}_{row.id}"
