"""``plan_transfer`` accepts a bulk payment that the payer can afford.

Only accepted plans are covered here; denials (unknown firm, self-payment, insufficient funds,
balance limit) are in ``test_transfer_insufficient_funds.py`` and
``test_transfer_business_denials.py``. Every expectation is a complete ``TransferPlan`` value.
"""

import dataclasses
from uuid import UUID

import pytest

from firm_payments.domain.firm import Firm
from firm_payments.domain.money import MAX_BALANCE_CENTS, Money
from firm_payments.domain.transfer import PaymentOrder, TransferPlan, plan_transfer

PINECREST = Firm(1, UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"), Money(5_000_000))
LOPEZ = Firm(2, UUID("8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"), Money(50_000))
NAIR = Firm(3, UUID("e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"), Money(200_000))

SAMPLE_ORDERS = (
    PaymentOrder(NAIR.uuid, Money(625_000), "Overflow returns, August 2026"),
    PaymentOrder(NAIR.uuid, Money(580_050), "Amended returns, August 2026"),
    PaymentOrder(LOPEZ.uuid, Money(120_075), "Bookkeeping cleanup, 3 clients"),
)


def by_uuid(*firms: Firm) -> dict[UUID, Firm]:
    """The mapping ``lock_by_uuids`` would return for ``firms``."""
    return {firm.uuid: firm for firm in firms}


def test_plans_the_sample_request_with_the_balances_from_the_task() -> None:
    """AC-1: total $13,251.25; Pinecrest 36,748.75, Lopez 1,700.75, Nair 14,050.50."""
    # Given the three sample firms, When Pinecrest's sample request is planned
    plan = plan_transfer(PINECREST.uuid, SAMPLE_ORDERS, by_uuid(PINECREST, LOPEZ, NAIR))

    # Then the plan debits the total and credits Nair with both of its payments
    assert plan == TransferPlan(
        payer=PINECREST,
        orders=SAMPLE_ORDERS,
        total=Money(1_325_125),
        new_balances=((1, 3_674_875), (2, 170_075), (3, 1_405_050)),
    )


def test_payer_may_spend_its_whole_balance_and_ends_at_zero() -> None:
    """AC-3: a balance of $100.00 covers payments totalling exactly $100.00."""
    # Given a payer with exactly $100.00
    payer = Firm(10, UUID("00000000-0000-4000-8000-00000000000a"), Money(10_000))
    payee = Firm(11, UUID("00000000-0000-4000-8000-00000000000b"), Money(0))
    orders = (
        PaymentOrder(payee.uuid, Money(9_999), "Almost all"),
        PaymentOrder(payee.uuid, Money(1), "The last cent"),
    )

    # When it pays exactly $100.00
    plan = plan_transfer(payer.uuid, orders, by_uuid(payer, payee))

    # Then the plan is accepted and the payer ends at $0.00
    assert plan == TransferPlan(
        payer=payer, orders=orders, total=Money(10_000), new_balances=((10, 0), (11, 10_000))
    )


def test_several_payments_to_the_same_payee_credit_their_sum_once_per_firm() -> None:
    """Each payment stays separate in the plan; the payee's new balance gets their sum."""
    payer = Firm(5, UUID("00000000-0000-4000-8000-000000000005"), Money(1_000_000))
    payee = Firm(6, UUID("00000000-0000-4000-8000-000000000006"), Money(50))
    orders = (
        PaymentOrder(payee.uuid, Money(100), "First"),
        PaymentOrder(payee.uuid, Money(200), "Second"),
        PaymentOrder(payee.uuid, Money(300), "Third"),
    )

    plan = plan_transfer(payer.uuid, orders, by_uuid(payer, payee))

    assert plan == TransferPlan(
        payer=payer, orders=orders, total=Money(600), new_balances=((5, 999_400), (6, 650))
    )


def test_new_balances_are_sorted_by_firm_id_whatever_the_request_order() -> None:
    """``new_balances`` follow id order (the lock order), not request order."""
    # Given a payer whose id lies between its payees' ids, paying the higher id first
    payer = Firm(7, UUID("00000000-0000-4000-8000-000000000007"), Money(10_000))
    high = Firm(12, UUID("00000000-0000-4000-8000-000000000012"), Money(1))
    low = Firm(3, UUID("00000000-0000-4000-8000-000000000003"), Money(2))
    orders = (
        PaymentOrder(high.uuid, Money(1_000), "To the higher id"),
        PaymentOrder(low.uuid, Money(2_000), "To the lower id"),
    )

    plan = plan_transfer(payer.uuid, orders, by_uuid(high, payer, low))

    # Then the orders keep request order and the balances follow id order
    assert plan.orders == orders
    assert plan.new_balances == ((3, 2_002), (7, 7_000), (12, 1_001))
    assert plan.total == Money(3_000)
    assert plan.payer == payer


def test_a_single_payment_of_one_cent_is_planned() -> None:
    """AC-4: the smallest payment moves exactly one cent."""
    payer = Firm(1, UUID("00000000-0000-4000-8000-000000000101"), Money(1))
    payee = Firm(2, UUID("00000000-0000-4000-8000-000000000102"), Money(0))
    orders = (PaymentOrder(payee.uuid, Money(1), "One cent"),)

    plan = plan_transfer(payer.uuid, orders, by_uuid(payer, payee))

    assert plan == TransferPlan(
        payer=payer, orders=orders, total=Money(1), new_balances=((1, 0), (2, 1))
    )


def test_a_payee_may_reach_exactly_the_balance_limit() -> None:
    """A credit that lands exactly on MAX_BALANCE_CENTS is still accepted."""
    payer = Firm(1, UUID("00000000-0000-4000-8000-000000000201"), Money(500))
    payee = Firm(2, UUID("00000000-0000-4000-8000-000000000202"), Money(MAX_BALANCE_CENTS - 500))
    orders = (PaymentOrder(payee.uuid, Money(500), "Up to the limit"),)

    plan = plan_transfer(payer.uuid, orders, by_uuid(payer, payee))

    assert plan.new_balances == ((1, 0), (2, MAX_BALANCE_CENTS))


def test_an_accepted_plan_conserves_money() -> None:
    """The payer's debit equals the sum of all credits."""
    plan = plan_transfer(PINECREST.uuid, SAMPLE_ORDERS, by_uuid(PINECREST, LOPEZ, NAIR))

    before = PINECREST.balance.cents + LOPEZ.balance.cents + NAIR.balance.cents
    after = sum(cents for _, cents in plan.new_balances)
    assert after == before
    assert plan.total.cents == sum(order.amount.cents for order in SAMPLE_ORDERS)


def test_a_plan_is_immutable() -> None:
    plan = plan_transfer(PINECREST.uuid, SAMPLE_ORDERS, by_uuid(PINECREST, LOPEZ, NAIR))

    with pytest.raises(dataclasses.FrozenInstanceError):
        plan.total = Money(0)  # type: ignore[misc]
