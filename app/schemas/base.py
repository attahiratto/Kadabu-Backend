# app/schemas/base.py
from typing import Annotated

from flask import request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ..errors import ApiError
from ..phones import PhoneError, normalise_phone


class Strict(BaseModel):
    """Every request body: unknown fields refused, no type coercion ("12" or 12.0 is not 12; audit M5)."""

    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


Name = Annotated[str, StringConstraints(min_length=1, max_length=120)]
ShortText = Annotated[str, StringConstraints(max_length=500)]
Naira = Annotated[int, Field(ge=0, le=10_000_000_000)]  # whole naira, up to ₦10bn
Packs = Annotated[int, Field(ge=0, le=1_000_000)]


class HasPhone(Strict):
    phone: Annotated[str, StringConstraints(min_length=4, max_length=30)]

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        try:
            return normalise_phone(v)
        except PhoneError as e:
            raise ValueError(str(e)) from e


def parse[M: BaseModel](model: type[M]) -> M:
    raw = request.get_data(cache=True) or b"{}"
    if not request.is_json and raw != b"{}":
        raise ApiError(415, "VALIDATION", "Send JSON.")
    return model.model_validate_json(raw, strict=True)
