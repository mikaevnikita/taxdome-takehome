"""``plan_transfer`` denies a request whose total exceeds the payer's balance (AC-2).

The total is computed from all orders of the request; a payer balance below it raises
``InsufficientFunds`` carrying the payer's balance and that total. Paying exactly the balance is
accepted (``test_transfer.py``). The funds check (3) comes before the payee balance-limit check
(4); the checks 1 and 2 (unknown firm, self-payment) are in ``test_transfer_business_denials.py``.
"""

from uuid import UUID

import pytest

from firm_payments.domain.errors import DomainError, InsufficientFunds
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import MAX_PAYMENT_CENTS, Money
from firm_payments.domain.transfer import PaymentOrder, plan_transfer

PAYER = Firm(10, UUID("00000000-0000-4000-8000-00000000000a"), Money(10_000))
FIRST = Firm(11, UUID("00000000-0000-4000-8000-00000000000b"), Money(0))
SECOND = Firm(4, UUID("00000000-0000-4000-8000-000000000004"), Money(250))


def by_uuid(*firms: Firm) -> dict[UUID, Firm]:
    """The mapping ``lock_by_uuids`` would return for ``firms``."""
    return {firm.uuid: firm for firm in firms}


def test_denies_a_payer_with_100_dollars_paying_100_dollars_and_1_cent() -> None:
    """AC-2: a balance of $100.00 does not cover one payment of $100.01."""
    # Given a payer with exactly $100.00
    orders = (PaymentOrder(FIRST.uuid, Money(10_001), "One cent too much"),)

    # When it tries to pay $100.01, Then the request is denied for insufficient funds
    with pytest.raises(InsufficientFunds) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, FIRST))

    # And the error carries the payer's balance and the server-computed total
    assert raised.value.balance == Money(10_000)
    assert raised.value.total == Money(10_001)
    assert isinstance(raised.value, DomainError)
    assert str(raised.value) == "insufficient funds"


def test_denies_when_only_the_sum_of_several_payments_exceeds_the_balance() -> None:
    """AC-2: each payment fits the balance alone; together they are one cent too much."""
    # Given payments of $50.00 and $50.01 to two payees, each below the payer's $100.00
    orders = (
        PaymentOrder(FIRST.uuid, Money(5_000), "Half"),
        PaymentOrder(SECOND.uuid, Money(5_001), "Half and a cent"),
    )

    # When the request is planned, Then the whole request is denied
    with pytest.raises(InsufficientFunds) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, FIRST, SECOND))

    assert (raised.value.balance, raised.value.total) == (Money(10_000), Money(10_001))


def test_denies_when_payments_to_the_same_payee_together_exceed_the_balance() -> None:
    """AC-2: payments to one payee count separately towards the total."""
    orders = (
        PaymentOrder(FIRST.uuid, Money(4_000), "First"),
        PaymentOrder(FIRST.uuid, Money(4_000), "Second"),
        PaymentOrder(FIRST.uuid, Money(2_001), "Third"),
    )

    with pytest.raises(InsufficientFunds) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, FIRST))

    assert (raised.value.balance, raised.value.total) == (Money(10_000), Money(10_001))


def test_denies_a_payer_with_a_zero_balance_paying_one_cent() -> None:
    """A firm with nothing cannot pay even the smallest amount."""
    broke = Firm(20, UUID("00000000-0000-4000-8000-000000000020"), Money(0))
    orders = (PaymentOrder(FIRST.uuid, Money(1), "One cent"),)

    with pytest.raises(InsufficientFunds) as raised:
        plan_transfer(broke.uuid, orders, by_uuid(broke, FIRST))

    assert (raised.value.balance, raised.value.total) == (Money(0), Money(1))


def test_denies_the_largest_request_when_the_balance_is_one_cent_short() -> None:
    """1000 payments of $1,000,000,000.00 against a balance one cent below them."""
    # Given the largest possible total (1000 x MAX_PAYMENT_CENTS) and a payer one cent short
    largest_total = 1000 * MAX_PAYMENT_CENTS
    rich = Firm(30, UUID("00000000-0000-4000-8000-000000000030"), Money(largest_total - 1))
    orders = tuple(
        PaymentOrder(FIRST.uuid, Money(MAX_PAYMENT_CENTS), f"Payment {n}") for n in range(1000)
    )

    # When it is planned, Then it is denied with the exact total in cents
    with pytest.raises(InsufficientFunds) as raised:
        plan_transfer(rich.uuid, orders, by_uuid(rich, FIRST))

    assert raised.value.balance == Money(99_999_999_999_999)
    assert raised.value.total == Money(100_000_000_000_000)
