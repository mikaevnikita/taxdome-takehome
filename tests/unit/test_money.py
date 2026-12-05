"""Money parsing and formatting on the happy path (AC-4).

``parse_amount`` turns valid client strings into integer cents; ``format_amount`` renders cents
with exactly two decimals (contract ``AmountOut``). The rejection matrix (zero, signs, exponents,
whitespace, ...) is in ``test_money_rejections.py``; here only accepted inputs and the positive
bounds are covered.
"""

import dataclasses
import re

import pytest

from firm_payments.domain.money import (
    MAX_BALANCE_CENTS,
    MAX_PAYMENT_CENTS,
    MAX_PAYMENTS_PER_REQUEST,
    Money,
    format_amount,
    parse_amount,
)

AMOUNT_OUT_PATTERN = re.compile(r"(0|[1-9][0-9]*)\.[0-9]{2}")


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("300", 30_000),
        ("5800.5", 580_050),
        ("1200.75", 120_075),
        ("0.01", 1),
    ],
)
def test_parses_the_task_amounts_into_exact_cents(text: str, cents: int) -> None:
    """AC-4: "300", "5800.5", "1200.75", "0.01" are stored as 30000, 580050, 120075, 1 cents."""
    # When the amount is parsed
    amount = parse_amount(text)

    # Then it is exactly that many cents, as an int (never a float)
    assert amount == Money(cents)
    assert type(amount.cents) is int


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        ("1", 100),
        ("6250", 625_000),
        ("0.1", 10),
        ("0.10", 10),
        ("0.5", 50),
        ("0.50", 50),
        ("0.99", 99),
        ("1.05", 105),
        ("10.1", 1_010),
        ("10.10", 1_010),
        ("100.00", 10_000),
        ("12345.67", 1_234_567),
        ("999999999.99", 99_999_999_999),
        ("1000000000", 100_000_000_000),
        ("1000000000.0", 100_000_000_000),
        ("1000000000.00", 100_000_000_000),
    ],
)
def test_parses_valid_amounts_with_zero_one_or_two_decimals(text: str, cents: int) -> None:
    """AC-4: one or two decimals and a single leading 0 before the dot are accepted."""
    assert parse_amount(text) == Money(cents)


def test_service_limits_have_the_documented_values() -> None:
    """The limits the rest of the service relies on."""
    assert MAX_PAYMENT_CENTS == 100_000_000_000
    assert MAX_PAYMENTS_PER_REQUEST == 1000
    assert MAX_BALANCE_CENTS == 9_000_000_000_000_000_000


@pytest.mark.parametrize(
    ("cents", "text"),
    [
        (0, "0.00"),
        (1, "0.01"),
        (9, "0.09"),
        (10, "0.10"),
        (99, "0.99"),
        (100, "1.00"),
        (105, "1.05"),
        (30_000, "300.00"),
        (625_000, "6250.00"),
        (580_050, "5800.50"),
        (120_075, "1200.75"),
        (1_325_125, "13251.25"),
        (3_674_875, "36748.75"),
        (170_075, "1700.75"),
        (1_405_050, "14050.50"),
        (100_000_000_000, "1000000000.00"),
        (9_000_000_000_000_000_000, "90000000000000000.00"),
        (8_999_999_999_999_999_999, "89999999999999999.99"),
    ],
)
def test_formats_cents_as_dollars_with_exactly_two_decimals(cents: int, text: str) -> None:
    """Output amounts always have two decimals; no float rounding even near the limit."""
    formatted = format_amount(Money(cents))

    assert formatted == text
    assert AMOUNT_OUT_PATTERN.fullmatch(formatted)


@pytest.mark.parametrize(
    "text", ["300", "5800.5", "1200.75", "0.01", "6250", "0.50", "1000000000.00"]
)
def test_formatting_a_parsed_amount_keeps_its_value(text: str) -> None:
    """Parse then format then parse again gives the same number of cents."""
    amount = parse_amount(text)

    assert parse_amount(format_amount(amount)) == amount


def test_money_is_immutable() -> None:
    amount = Money(100)

    with pytest.raises(dataclasses.FrozenInstanceError):
        amount.cents = 200  # type: ignore[misc]

    assert amount == Money(100)
