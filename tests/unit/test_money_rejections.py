"""``parse_amount`` rejects every amount outside the format and the bounds (AC-5).

Format (``re.ASCII``, ``fullmatch``): ``^(0|[1-9][0-9]*)(\\.[0-9]{1,2})?$``; bounds 1 cent ..
``MAX_PAYMENT_CENTS`` ($1,000,000,000.00). Every rejection raises ``InvalidAmount`` carrying the
input as ``text`` and a short fixed ``reason`` that never echoes the input. Accepted values of
AC-4, including the inclusive bounds "0.01", "999999999.99" and "1000000000.00", are covered by
``tests/unit/test_money.py``.
"""

import pytest

from firm_payments.domain.errors import InvalidAmount
from firm_payments.domain.money import parse_amount

AC5_STRING_AMOUNTS = [
    pytest.param("0", id="zero"),
    pytest.param("0.00", id="zero with two decimals"),
    pytest.param("-1", id="negative"),
    pytest.param("+1", id="plus sign"),
    pytest.param("1e3", id="exponent"),
    pytest.param(" 1", id="leading space"),
    pytest.param("1.234", id="three decimals"),
    pytest.param("1.", id="trailing dot"),
    pytest.param(".5", id="leading dot"),
    pytest.param("01", id="leading zero"),
    pytest.param("\u0661\u0662", id="arabic-indic digits"),
]
"""The string amounts listed verbatim in AC-5."""

MORE_REJECTED_AMOUNTS = [
    pytest.param("", id="empty"),
    pytest.param("0.0", id="zero with one decimal"),
    pytest.param("00", id="double zero"),
    pytest.param("00.50", id="leading zeros before the dot"),
    pytest.param("-0.01", id="negative cent"),
    pytest.param("1e-2", id="negative exponent"),
    pytest.param("1\n", id="trailing newline"),
    pytest.param("1 000", id="inner space"),
    pytest.param("1,000", id="thousands comma"),
    pytest.param("1,5", id="decimal comma"),
    pytest.param("1_000", id="underscore separator"),
    pytest.param("0x10", id="hexadecimal"),
    pytest.param("1.2.3", id="two dots"),
    pytest.param(".", id="dot only"),
    pytest.param("$1", id="currency sign"),
    pytest.param("1.00 USD", id="currency suffix"),
    pytest.param("NaN", id="nan"),
    pytest.param("Infinity", id="infinity"),
    pytest.param("\uff11\uff12", id="full-width digits"),
    pytest.param("1.\u0665", id="non-ASCII decimal digit"),
    pytest.param("\u00b2", id="superscript two"),
]
"""Further format violations (signs, separators, whitespace, non-ASCII digits)."""

ABOVE_MAXIMUM = [
    pytest.param("1000000000.01", id="one cent above the maximum"),
    pytest.param("1000000001", id="one dollar above the maximum"),
    pytest.param("9999999999.99", id="ten billion minus a cent"),
    pytest.param("99999999999999999999", id="twenty digits"),
    pytest.param("1" + "0" * 4400, id="beyond the int conversion digit limit"),
]
"""Well-formed amounts above ``MAX_PAYMENT_CENTS`` (> $1,000,000,000.00)."""


def assert_rejected(text: str) -> InvalidAmount:
    """Parse ``text``, expect ``InvalidAmount`` with the input and a safe fixed reason."""
    with pytest.raises(InvalidAmount) as caught:
        parse_amount(text)
    error = caught.value
    assert error.text == text
    assert isinstance(error.reason, str)
    assert error.reason.strip()
    # The reason is a fixed text: it never contains digits, so it cannot echo an amount.
    assert not any(character.isdigit() for character in error.reason)
    return error


@pytest.mark.parametrize("text", AC5_STRING_AMOUNTS)
def test_rejects_every_string_amount_listed_in_ac5(text: str) -> None:
    """AC-5: "0", "0.00", "-1", "+1", "1e3", " 1", "1.234", "1.", ".5", "01", "١٢" are invalid."""
    assert_rejected(text)


@pytest.mark.parametrize("text", MORE_REJECTED_AMOUNTS)
def test_rejects_amounts_that_break_the_documented_format(text: str) -> None:
    """Signs, exponents, whitespace, separators, extra or missing decimals and non-ASCII digits
    are rejected."""
    assert_rejected(text)


@pytest.mark.parametrize("text", ABOVE_MAXIMUM)
def test_rejects_amounts_above_one_billion_dollars(text: str) -> None:
    """A single payment is at most $1,000,000,000.00; above it is invalid, including numbers too
    long for Python's default int conversion (no ``ValueError`` leaks)."""
    assert_rejected(text)
