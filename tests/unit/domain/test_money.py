"""Amount parsing and formatting; docs/architecture.md section 10, domain.

Format: ``^(0|[1-9][0-9]*)(\\.[0-9]{1,2})?$`` (ASCII), 1 <= cents <= 100,000,000,000.
"""

import pytest

from firm_payments.domain.errors import InvalidAmount
from firm_payments.domain.money import INVALID_AMOUNT_REASON, Money, format_amount, parse_amount


@pytest.mark.parametrize(
    ("text", "cents"),
    [
        pytest.param("300", 30_000, id="whole dollars"),
        pytest.param("5800.5", 580_050, id="one decimal"),
        pytest.param("1200.75", 120_075, id="two decimals"),
        pytest.param("0.01", 1, id="one cent"),
        pytest.param("0.50", 50, id="zero before the dot"),
        pytest.param("1000000000.00", 100_000_000_000, id="maximum"),
    ],
)
def test_parse_amount_accepts_valid_strings_as_exact_integer_cents(text: str, cents: int) -> None:
    """The strings "300", "5800.5", "1200.75", "0.01" are 30000, 580050, 120075, 1 cents."""
    amount = parse_amount(text)

    assert amount == Money(cents)
    assert type(amount.cents) is int


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("0", id="zero"),
        pytest.param("0.00", id="zero with decimals"),
        pytest.param("-1", id="negative"),
        pytest.param("+1", id="plus sign"),
        pytest.param("1e3", id="exponent"),
        pytest.param(" 1", id="leading space"),
        pytest.param("1.234", id="three decimals"),
        pytest.param("1.", id="trailing dot"),
        pytest.param(".5", id="leading dot"),
        pytest.param("01", id="leading zero"),
        pytest.param("١٢", id="arabic-indic digits"),
        pytest.param("", id="empty"),
        pytest.param("1000000000.01", id="one cent over the maximum"),
        pytest.param("10000000000", id="eleven dollar digits"),
    ],
)
def test_parse_amount_rejects_everything_outside_the_format_and_bounds(text: str) -> None:
    """Each string is rejected with ``InvalidAmount`` carrying the input and the fixed
    contract reason (never the input)."""
    with pytest.raises(InvalidAmount) as caught:
        parse_amount(text)

    assert caught.value.text == text
    assert caught.value.reason == INVALID_AMOUNT_REASON


@pytest.mark.parametrize(
    ("cents", "text"),
    [
        pytest.param(30_000, "300.00", id="whole dollars"),
        pytest.param(1, "0.01", id="one cent"),
        pytest.param(580_050, "5800.50", id="ten cents digit"),
        pytest.param(1_325_125, "13251.25", id="sample total"),
    ],
)
def test_money_is_formatted_with_exactly_two_decimals(cents: int, text: str) -> None:
    """Output amounts always have two decimals."""
    assert format_amount(Money(cents)) == text
