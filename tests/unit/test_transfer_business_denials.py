"""``plan_transfer`` denies unknown firms, self-payments and payee balance-limit breaches.

Checks of ``plan_transfer``, first failure wins:
1. payer or any payee missing from ``firms_by_uuid`` -> ``UnknownFirm(uuids)``, where ``uuids``
   lists every missing firm (payer and payees), sorted, without duplicates (AC-7);
2. any payee equals the payer -> ``SelfPayment(payer uuid)`` (AC-8);
3. payer balance < total -> ``InsufficientFunds`` (``test_transfer_insufficient_funds.py``);
4. a payee's balance plus the sum of all its credits in the request > ``MAX_BALANCE_CENTS`` ->
   ``BalanceLimitExceeded(payee uuid)``; exactly ``MAX_BALANCE_CENTS`` is accepted. When several
   payees break the limit, the first offending payee in request order is reported (AC-13).

The whole check order is pinned in one table,
``test_the_first_failing_check_wins_when_a_request_breaks_several_rules``.
"""

from uuid import UUID

import pytest

from firm_payments.domain.errors import (
    BalanceLimitExceeded,
    DomainError,
    InsufficientFunds,
    SelfPayment,
    UnknownFirm,
)
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import MAX_BALANCE_CENTS, Money
from firm_payments.domain.transfer import PaymentOrder, TransferPlan, plan_transfer

# Ids and uuids are chosen so that id order, uuid order and request order differ.
PAYER = Firm(20, UUID("50000000-0000-4000-8000-000000000020"), Money(10_000))
FIRST = Firm(31, UUID("70000000-0000-4000-8000-000000000031"), Money(0))
SECOND = Firm(5, UUID("30000000-0000-4000-8000-000000000005"), Money(250))
NEAR_LIMIT = Firm(9, UUID("90000000-0000-4000-8000-000000000009"), Money(MAX_BALANCE_CENTS - 500))
AT_LIMIT = Firm(2, UUID("20000000-0000-4000-8000-000000000002"), Money(MAX_BALANCE_CENTS))

MISSING_HIGH = UUID("f0000000-0000-4000-8000-0000000000ff")
MISSING_MID = UUID("80000000-0000-4000-8000-000000000080")
MISSING_LOW = UUID("10000000-0000-4000-8000-000000000010")


def by_uuid(*firms: Firm) -> dict[UUID, Firm]:
    """The mapping ``lock_by_uuids`` would return: only the firms that exist."""
    return {firm.uuid: firm for firm in firms}


def pay(payee_uuid: UUID, cents: int, description: str = "Payment") -> PaymentOrder:
    """One payment order of ``cents`` to ``payee_uuid``."""
    return PaymentOrder(payee_uuid, Money(cents), description)


# --- 1. unknown firm (AC-7) -----------------------------------------------------------------


def test_denies_a_payer_that_does_not_exist() -> None:
    """AC-7: an unknown payer -> ``UnknownFirm`` naming exactly the payer's uuid."""
    # Given a payer uuid that is not among the locked firms
    orders = (pay(FIRST.uuid, 100),)

    # When the request is planned, Then it is denied as an unknown firm
    with pytest.raises(UnknownFirm) as raised:
        plan_transfer(MISSING_MID, orders, by_uuid(FIRST))

    assert raised.value.uuids == (MISSING_MID,)
    assert isinstance(raised.value, DomainError)
    assert str(raised.value) == "unknown firm"


def test_denies_a_payee_that_does_not_exist() -> None:
    """AC-7: the only payee is unknown -> ``UnknownFirm`` naming exactly that payee."""
    orders = (pay(MISSING_LOW, 100),)

    with pytest.raises(UnknownFirm) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER))

    assert raised.value.uuids == (MISSING_LOW,)


def test_denies_a_request_whose_last_payee_does_not_exist() -> None:
    """AC-7 / AC-9: two valid payments, then one to an unknown payee, deny the whole request."""
    orders = (pay(FIRST.uuid, 100, "Fine"), pay(SECOND.uuid, 200, "Fine"), pay(MISSING_HIGH, 1))

    with pytest.raises(UnknownFirm) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, FIRST, SECOND))

    assert raised.value.uuids == (MISSING_HIGH,)


def test_lists_every_unknown_firm_sorted_and_without_duplicates() -> None:
    """``UnknownFirm.uuids``: payer and payees, sorted by uuid, each unknown uuid once."""
    # Given an unknown payer and two unknown payees, one of them paid twice, in unsorted order
    orders = (
        pay(MISSING_HIGH, 100, "High"),
        pay(FIRST.uuid, 100, "Known"),
        pay(MISSING_LOW, 100, "Low"),
        pay(MISSING_HIGH, 100, "High again"),
    )

    # When the request is planned
    with pytest.raises(UnknownFirm) as raised:
        plan_transfer(MISSING_MID, orders, by_uuid(FIRST))

    # Then every unknown uuid is named exactly once, in ascending order
    assert raised.value.uuids == (MISSING_LOW, MISSING_MID, MISSING_HIGH)


def test_lists_only_the_unknown_payees_when_the_payer_exists() -> None:
    """``UnknownFirm.uuids`` names the missing firms only, never a known payer or payee."""
    orders = (pay(MISSING_HIGH, 1), pay(SECOND.uuid, 1), pay(MISSING_LOW, 1), pay(FIRST.uuid, 1))

    with pytest.raises(UnknownFirm) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, FIRST, SECOND))

    assert raised.value.uuids == (MISSING_LOW, MISSING_HIGH)


# --- 2. self-payment (AC-8) -----------------------------------------------------------------


def test_denies_a_payer_paying_itself() -> None:
    """AC-8: the only payment goes to the payer -> ``SelfPayment`` naming the payer."""
    orders = (pay(PAYER.uuid, 100, "To myself"),)

    with pytest.raises(SelfPayment) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER))

    assert raised.value.firm_uuid == PAYER.uuid
    assert isinstance(raised.value, DomainError)
    assert str(raised.value) == "self payment"


def test_denies_the_whole_request_when_one_of_several_payments_goes_to_the_payer() -> None:
    """AC-8: a self-payment in the middle of valid payments denies the whole request."""
    orders = (pay(FIRST.uuid, 100), pay(PAYER.uuid, 100, "To myself"), pay(SECOND.uuid, 100))

    with pytest.raises(SelfPayment) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, FIRST, SECOND))

    assert raised.value.firm_uuid == PAYER.uuid


def test_payer_with_the_limit_balance_paying_itself_is_a_self_payment() -> None:
    """A payer at the balance limit paying itself is denied as a self-payment, not a limit."""
    rich = Firm(40, UUID("40000000-0000-4000-8000-000000000040"), Money(MAX_BALANCE_CENTS))
    orders = (pay(rich.uuid, 1, "To myself"),)

    with pytest.raises(SelfPayment) as raised:
        plan_transfer(rich.uuid, orders, by_uuid(rich))

    assert raised.value.firm_uuid == rich.uuid


# --- 4. payee balance limit (AC-13) ---------------------------------------------------------


def test_denies_a_payment_that_pushes_the_payee_one_cent_over_the_limit() -> None:
    """AC-13: payee at MAX - $5.00 receiving $5.01 -> ``BalanceLimitExceeded``."""
    # Given a payee $5.00 below the balance limit
    orders = (pay(NEAR_LIMIT.uuid, 501, "One cent too much"),)

    # When a payment would bring it to MAX + 1 cent, Then it is denied naming that payee
    with pytest.raises(BalanceLimitExceeded) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, NEAR_LIMIT))

    assert raised.value.payee_uuid == NEAR_LIMIT.uuid
    assert isinstance(raised.value, DomainError)
    assert str(raised.value) == "balance limit exceeded"


def test_accepts_a_payment_that_brings_the_payee_exactly_to_the_limit() -> None:
    """AC-13 boundary: payee at MAX - $5.00 receiving exactly $5.00 is accepted."""
    orders = (pay(NEAR_LIMIT.uuid, 500, "Exactly to the limit"),)

    plan = plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, NEAR_LIMIT))

    assert plan == TransferPlan(
        payer=PAYER,
        orders=orders,
        total=Money(500),
        new_balances=((9, MAX_BALANCE_CENTS), (20, 9_500)),
    )


def test_denies_one_cent_to_a_payee_already_at_the_limit() -> None:
    """AC-13: a payee at exactly MAX_BALANCE_CENTS cannot receive even one cent."""
    orders = (pay(AT_LIMIT.uuid, 1, "One cent"),)

    with pytest.raises(BalanceLimitExceeded) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, AT_LIMIT))

    assert raised.value.payee_uuid == AT_LIMIT.uuid


def test_sums_several_credits_to_one_payee_against_the_limit() -> None:
    """AC-13: $3.00 + $2.01 to a payee $5.00 below the limit; each alone would fit."""
    orders = (
        pay(NEAR_LIMIT.uuid, 300, "First"),
        pay(FIRST.uuid, 100, "Someone else"),
        pay(NEAR_LIMIT.uuid, 201, "Second"),
    )

    with pytest.raises(BalanceLimitExceeded) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, FIRST, NEAR_LIMIT))

    assert raised.value.payee_uuid == NEAR_LIMIT.uuid


def test_accepts_several_credits_that_sum_exactly_to_the_limit() -> None:
    """AC-13 boundary: $3.00 + $2.00 to a payee $5.00 below the limit is accepted."""
    orders = (pay(NEAR_LIMIT.uuid, 300, "First"), pay(NEAR_LIMIT.uuid, 200, "Second"))

    plan = plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, NEAR_LIMIT))

    assert plan.new_balances == ((9, MAX_BALANCE_CENTS), (20, 9_500))
    assert plan.total == Money(500)


def test_the_limit_uses_the_payees_current_balance_not_only_the_credit() -> None:
    """AC-13: the same $5.01 is fine for an empty payee and denied for one near the limit."""
    orders = (pay(FIRST.uuid, 501, "To the empty payee"),)
    plan = plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, FIRST))
    assert plan.new_balances == ((20, 9_499), (31, 501))

    with pytest.raises(BalanceLimitExceeded):
        plan_transfer(PAYER.uuid, (pay(NEAR_LIMIT.uuid, 501),), by_uuid(PAYER, NEAR_LIMIT))


def test_reports_the_first_over_limit_payee_in_request_order() -> None:
    """When several payees break the limit, the first one in request order is named."""
    # Given two over-limit payees; the one paid first has the larger id and the larger uuid
    orders = (
        pay(FIRST.uuid, 100, "Fine"),
        pay(NEAR_LIMIT.uuid, 501, "First breach"),
        pay(AT_LIMIT.uuid, 1, "Second breach"),
    )

    with pytest.raises(BalanceLimitExceeded) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, FIRST, NEAR_LIMIT, AT_LIMIT))

    # Then the payee of the earlier payment is reported
    assert raised.value.payee_uuid == NEAR_LIMIT.uuid


def test_reports_the_first_over_limit_payee_in_request_order_when_paid_in_reverse() -> None:
    """The reverse request order reports the other payee (order, not id or uuid)."""
    orders = (pay(AT_LIMIT.uuid, 1, "First breach"), pay(NEAR_LIMIT.uuid, 501, "Second breach"))

    with pytest.raises(BalanceLimitExceeded) as raised:
        plan_transfer(PAYER.uuid, orders, by_uuid(PAYER, NEAR_LIMIT, AT_LIMIT))

    assert raised.value.payee_uuid == AT_LIMIT.uuid


# --- check order: the first failing check wins ---------------------------------------------


@pytest.mark.parametrize(
    ("payer_uuid", "orders", "firms", "expected"),
    [
        pytest.param(
            PAYER.uuid,
            (pay(FIRST.uuid, 50_000, "Too much"), pay(MISSING_LOW, 100, "Nobody")),
            (PAYER, FIRST),
            UnknownFirm((MISSING_LOW,)),
            id="1 before 3: unknown payee and overspend",
        ),
        pytest.param(
            MISSING_MID,
            (pay(FIRST.uuid, 100), pay(MISSING_MID, 100, "To itself")),
            (FIRST,),
            UnknownFirm((MISSING_MID,)),
            id="1 before 2: unknown payer paying its own uuid, listed once",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(PAYER.uuid, 100, "To itself"), pay(MISSING_HIGH, 100, "Nobody")),
            (PAYER,),
            UnknownFirm((MISSING_HIGH,)),
            id="1 before 2: self-payment next to an unknown payee",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(AT_LIMIT.uuid, 1, "Over the limit"), pay(MISSING_LOW, 1, "Nobody")),
            (PAYER, AT_LIMIT),
            UnknownFirm((MISSING_LOW,)),
            id="1 before 4: over-limit payee next to an unknown payee",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(PAYER.uuid, 10_001, "To myself, more than I have"),),
            (PAYER,),
            SelfPayment(PAYER.uuid),
            id="2 before 3: unaffordable self-payment",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(AT_LIMIT.uuid, 1, "Over the limit"), pay(PAYER.uuid, 1, "To myself")),
            (PAYER, AT_LIMIT),
            SelfPayment(PAYER.uuid),
            id="2 before 4: self-payment next to an over-limit payee",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(NEAR_LIMIT.uuid, 10_001, "Too much in both ways"),),
            (PAYER, NEAR_LIMIT),
            InsufficientFunds(balance=Money(10_000), total=Money(10_001)),
            id="3 before 4: unaffordable and over the limit",
        ),
    ],
)
def test_the_first_failing_check_wins_when_a_request_breaks_several_rules(
    payer_uuid: UUID,
    orders: tuple[PaymentOrder, ...],
    firms: tuple[Firm, ...],
    expected: DomainError,
) -> None:
    """Check order 1 -> 2 -> 3 -> 4: the error of the first failing check is raised, with
    exactly its attributes (unknown uuids, payer uuid, balance and total)."""
    # Given a request that breaks more than one rule
    # When it is planned
    with pytest.raises(DomainError) as raised:
        plan_transfer(payer_uuid, orders, by_uuid(*firms))

    # Then the error of the earliest check is raised, with exactly the expected attributes
    assert type(raised.value) is type(expected)
    assert vars(raised.value) == vars(expected)


# --- purity --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("orders", "error"),
    [
        pytest.param((pay(MISSING_LOW, 100),), UnknownFirm, id="unknown payee"),
        pytest.param((pay(PAYER.uuid, 100),), SelfPayment, id="self-payment"),
        pytest.param((pay(FIRST.uuid, 10_001),), InsufficientFunds, id="insufficient funds"),
        pytest.param((pay(NEAR_LIMIT.uuid, 501),), BalanceLimitExceeded, id="over the limit"),
    ],
)
def test_a_denied_plan_leaves_the_given_firms_unchanged(
    orders: tuple[PaymentOrder, ...], error: type[DomainError]
) -> None:
    """A business denial changes no firm snapshot it was given."""
    firms = by_uuid(PAYER, FIRST, NEAR_LIMIT)

    with pytest.raises(error):
        plan_transfer(PAYER.uuid, orders, firms)

    assert firms == {PAYER.uuid: PAYER, FIRST.uuid: FIRST, NEAR_LIMIT.uuid: NEAR_LIMIT}
    assert PAYER.balance == Money(10_000)
    assert NEAR_LIMIT.balance == Money(MAX_BALANCE_CENTS - 500)
