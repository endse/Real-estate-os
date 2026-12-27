import pytest

from app.domain.common import DomainError
from app.domain.phones import mask_phone, normalize_phone


@pytest.mark.parametrize(
    "raw",
    [
        "9812345678",
        "09812345678",
        "+91 98123 45678",
        "91-9812345678",
        "91 98123-45678",
        "  +919812345678 ",
        "098123 45678",
    ],
)
def test_indian_forms_become_e164(raw):
    assert normalize_phone(raw) == "+919812345678"


def test_foreign_number_and_other_region():
    assert normalize_phone("+1 650 253 0000") == "+16502530000"
    assert normalize_phone("650 253 0000", region="US") == "+16502530000"


@pytest.mark.parametrize(
    "raw", ["", "123", "not a number", "98123", "9812345678x", "+91 11111 11111", "9" * 40]
)
def test_invalid_numbers_are_refused(raw):
    with pytest.raises(DomainError) as caught:
        normalize_phone(raw)
    assert caught.value.code == "invalid_phone"


def test_mask_keeps_only_the_last_four_digits():
    assert mask_phone("+919812345678") == "******5678"
    assert mask_phone("123") == "******"
