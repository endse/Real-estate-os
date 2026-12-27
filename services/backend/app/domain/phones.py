"""Phone numbers are stored as E.164 and shown or logged masked."""

import re

import phonenumbers

from app.domain.common import DomainError

_ALLOWED = re.compile(r"\+?[0-9 ().\-]{6,24}")


def normalize_phone(raw: str, region: str = "IN") -> str:
    """Returns the number in E.164, reading numbers without a + as belonging to `region`."""
    invalid = DomainError("invalid_phone", "That is not a valid phone number.")
    candidate = (raw or "").strip()
    if not _ALLOWED.fullmatch(candidate):
        raise invalid
    try:
        number = phonenumbers.parse(candidate, region)
    except phonenumbers.NumberParseException:
        raise invalid from None
    if not phonenumbers.is_valid_number(number):
        raise invalid
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def mask_phone(phone: str) -> str:
    """Keeps only the last four digits, for logs."""
    digits = re.sub(r"[^0-9]", "", phone or "")
    return "******" + (digits[-4:] if len(digits) > 4 else "")
