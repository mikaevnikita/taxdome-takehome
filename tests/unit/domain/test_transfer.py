"""``plan_transfer`` accepts or denies a bulk payment on the locked firms.

docs/architecture.md section 10, domain. Checks in order,
first failure wins: unknown firm, self payment, insufficient funds, payee over
``MAX_BALANCE_CENTS``. Ids, uuids and request order differ on purpose.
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

PINECREST = Firm(1, UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"), Money(5_000_000))
LOPEZ = Firm(2, UUID("8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"), Money(50_000))
NAIR = Firm(3, UUID("e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"), Money(200_000))

PAYER = Firm(20, UUID("50000000-0000-4000-8000-000000000020"), Money(10_000))
"""A payer with $100.00."""
HIGH = Firm(31, UUID("10000000-0000-4000-8000-000000000031"), Money(0))
LOW = Firm(5, UUID("70000000-0000-4000-8000-000000000005"), Money(250))
NEAR_LIMIT = Firm(9, UUID("90000000-0000-4000-8000-000000000009"), Money(MAX_BALANCE_CENTS - 500))
MISSING = UUID("f0000000-0000-4000-8000-0000000000ff")
MISSING_LOW = UUID("00000000-0000-4000-8000-000000000001")


def by_uuid(*firms: Firm) -> dict[UUID, Firm]:
    """The mapping ``lock_by_uuids`` returns: only the firms that exist."""
    return {firm.uuid: firm for firm in firms}


def pay(payee: UUID, cents: int, description: str = "Payment") -> PaymentOrder:
    """One payment order of ``cents`` to ``payee``."""
    return PaymentOrder(payee, Money(cents), description)


SAMPLE_ORDERS = (
    pay(NAIR.uuid, 625_000, "Overflow returns, August 2026"),
    pay(NAIR.uuid, 580_050, "Amended returns, August 2026"),
    pay(LOPEZ.uuid, 120_075, "Bookkeeping cleanup, 3 clients"),
)


@pytest.mark.parametrize(
    ("payer", "orders", "firms", "expected"),
    [
        pytest.param(
            PINECREST,
            SAMPLE_ORDERS,
            (NAIR, PINECREST, LOPEZ),
            TransferPlan(
                PINECREST,
                SAMPLE_ORDERS,
                Money(1_325_125),
                ((1, 3_674_875), (2, 170_075), (3, 1_405_050)),
            ),
            id="sufficient: the sample, Nair credited with the sum of two payments",
        ),
        pytest.param(
            PAYER,
            (pay(HIGH.uuid, 9_999), pay(LOW.uuid, 1)),
            (PAYER, HIGH, LOW),
            TransferPlan(
                PAYER,
                (pay(HIGH.uuid, 9_999), pay(LOW.uuid, 1)),
                Money(10_000),
                ((5, 251), (20, 0), (31, 9_999)),
            ),
            id="exactly the balance: payer ends at zero, balances sorted by id",
        ),
        pytest.param(
            PAYER,
            (
                pay(LOW.uuid, 100, "First"),
                pay(LOW.uuid, 200, "Second"),
                pay(LOW.uuid, 300, "Third"),
            ),
            (PAYER, LOW),
            TransferPlan(
                PAYER,
                (
                    pay(LOW.uuid, 100, "First"),
                    pay(LOW.uuid, 200, "Second"),
                    pay(LOW.uuid, 300, "Third"),
                ),
                Money(600),
                ((5, 850), (20, 9_400)),
            ),
            id="several payments to one payee credited with their sum",
        ),
    ],
)
def test_plan_transfer_accepts_an_affordable_request_with_exact_new_balances(
    payer: Firm,
    orders: tuple[PaymentOrder, ...],
    firms: tuple[Firm, ...],
    expected: TransferPlan,
) -> None:
    """The plan debits the server-computed total, credits each payee with the sum
    of its payments; orders keep request order, ``new_balances`` are sorted by firm id."""
    # When the request is planned on the locked firms
    plan = plan_transfer(payer.uuid, orders, by_uuid(*firms))

    # Then the plan is exactly the expected one
    assert plan == expected


@pytest.mark.parametrize(
    ("payer_uuid", "orders", "firms", "expected"),
    [
        pytest.param(
            PAYER.uuid,
            (pay(HIGH.uuid, 5_000), pay(LOW.uuid, 5_001)),
            (PAYER, HIGH, LOW),
            InsufficientFunds(balance=Money(10_000), total=Money(10_001)),
            id="one cent short",
        ),
        pytest.param(
            MISSING,
            (pay(HIGH.uuid, 100),),
            (HIGH,),
            UnknownFirm((MISSING,)),
            id="unknown payer",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(HIGH.uuid, 100), pay(MISSING, 100), pay(MISSING_LOW, 1), pay(MISSING, 1)),
            (PAYER, HIGH),
            UnknownFirm((MISSING_LOW, MISSING)),
            id="unknown payees: every unknown uuid once, sorted",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(HIGH.uuid, 100), pay(PAYER.uuid, 100)),
            (PAYER, HIGH),
            SelfPayment(PAYER.uuid),
            id="self payment",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(LOW.uuid, 1), pay(NEAR_LIMIT.uuid, 300), pay(NEAR_LIMIT.uuid, 201)),
            (PAYER, LOW, NEAR_LIMIT),
            BalanceLimitExceeded(NEAR_LIMIT.uuid),
            id="payee one cent over the limit by the sum of its payments",
        ),
        pytest.param(
            MISSING,
            (pay(MISSING, 10_001), pay(NEAR_LIMIT.uuid, 501)),
            (NEAR_LIMIT,),
            UnknownFirm((MISSING,)),
            id="first failure wins: unknown before self payment and limit",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(PAYER.uuid, 10_001), pay(NEAR_LIMIT.uuid, 501)),
            (PAYER, NEAR_LIMIT),
            SelfPayment(PAYER.uuid),
            id="first failure wins: self payment before insufficient funds",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(NEAR_LIMIT.uuid, 10_001),),
            (PAYER, NEAR_LIMIT),
            InsufficientFunds(balance=Money(10_000), total=Money(10_001)),
            id="first failure wins: insufficient funds before the limit",
        ),
    ],
)
def test_plan_transfer_denies_with_the_first_failing_rule(
    payer_uuid: UUID,
    orders: tuple[PaymentOrder, ...],
    firms: tuple[Firm, ...],
    expected: DomainError,
) -> None:
    """The error of the first failing check, with exactly its
    attributes (unknown uuids, payer uuid, balance and total, payee uuid)."""
    with pytest.raises(DomainError) as raised:
        plan_transfer(payer_uuid, orders, by_uuid(*firms))

    assert type(raised.value) is type(expected)
    assert vars(raised.value) == vars(expected)
    assert str(raised.value) == str(expected)
