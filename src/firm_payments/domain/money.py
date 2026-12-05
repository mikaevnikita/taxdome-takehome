"""Money as integer US cents (never ``float``), amount parsing and formatting, numeric limits.

The largest possible total (1000 payments x 1e11 cents) stays far below the BIGINT limit, so no
arithmetic can overflow the database column.
"""

import re
from dataclasses import dataclass
from typing import Final

MAX_PAYMENT_CENTS: Final = 100_000_000_000
"""$1,000,000,000.00."""

MAX_PAYMENTS_PER_REQUEST: Final = 1000

MAX_BALANCE_CENTS: Final = 9_000_000_000_000_000_000
"""Largest balance a firm may reach; below the BIGINT maximum."""

AMOUNT_PATTERN: Final = re.compile(r"(0|[1-9][0-9]*)(\.[0-9]{1,2})?", re.ASCII)
"""Used with ``fullmatch``: ``match`` with ``$`` would accept a trailing newline."""

MAX_DOLLAR_DIGITS: Final = 10
"""Longer dollar parts are rejected before ``int()``, away from Python's int conversion limit."""

INVALID_AMOUNT_REASON: Final = (
    "must be a string of dollars with at most two decimals, greater than zero"
)
"""The contract's issue text; never echoes the input."""


@dataclass(frozen=True, slots=True)
class Money:
    """Integer US cents; not validated here, client input goes through ``parse_amount``."""

    cents: int


def parse_amount(text: str) -> Money:
    """Parse ``"300"``, ``"5800.5"``, ``"0.01"`` into cents with integer arithmetic only.

    Rejects zero, signs, exponents, whitespace, leading zeros, a bare dot, more than two decimals,
    non-ASCII digits and values above ``MAX_PAYMENT_CENTS`` with ``InvalidAmount``.
    """
    # domain/errors.py imports Money from this module, so the error is imported here.
    from firm_payments.domain.errors import InvalidAmount  # noqa: PLC0415

    match = AMOUNT_PATTERN.fullmatch(text)
    if match is None or len(match.group(1)) > MAX_DOLLAR_DIGITS:
        raise InvalidAmount(text, INVALID_AMOUNT_REASON)
    dollars, fraction = match.group(1), match.group(2)
    cents = int(dollars) * 100
    if fraction is not None:
        cents += int(fraction[1:].ljust(2, "0"))
    if not 1 <= cents <= MAX_PAYMENT_CENTS:
        raise InvalidAmount(text, INVALID_AMOUNT_REASON)
    return Money(cents)


def format_amount(amount: Money) -> str:
    """Format a non-negative amount with two decimals: 625000 -> ``"6250.00"``."""
    return f"{amount.cents // 100}.{amount.cents % 100:02d}"
