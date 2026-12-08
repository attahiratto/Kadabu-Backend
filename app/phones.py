# app/phones.py
"""Phone numbers in, E.164 out. Local Nigerian numbers (0803 000 1002) become +2348030001002."""

import re

_E164 = re.compile(r"^\+[1-9]\d{7,14}$")


class PhoneError(ValueError):
    pass


def normalise_phone(raw: str) -> str:
    if not isinstance(raw, str):
        raise PhoneError("Enter a phone number.")
    digits = re.sub(r"[\s\-().]", "", raw.strip())
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    if re.fullmatch(r"0[789][01]\d{8}", digits):  # local Nigerian mobile
        digits = "+234" + digits[1:]
    elif re.fullmatch(r"234[789][01]\d{8}", digits):
        digits = "+" + digits
    if digits.startswith("+234") and not re.fullmatch(r"\+234[789][01]\d{8}", digits):
        raise PhoneError("Enter a valid Nigerian mobile number.")
    if not _E164.fullmatch(digits):
        raise PhoneError("Enter a valid phone number.")
    return digits
