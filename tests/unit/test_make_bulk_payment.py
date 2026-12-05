"""The ``MakeBulkPayment`` use case over fake ports (AC-1, AC-2, AC-7, AC-8, AC-13).

The fake unit of work (``fake_use_case`` in ``tests/unit/conftest.py``) stands in for the
database port and records outcomes, not call order:
- an accepted request locks the payer and payees, sets the planned balances, writes the planned
  transfer under the key, saves the result under the key, commits once and returns the result;
- a denied request saves its ``Denial`` under the key, commits once, writes no transfer and sets
  no balance; ``denial_for`` maps each business denial to its code and fixed message;
- an error while writing propagates and nothing is committed;
- ``request_hash`` is the canonical SHA-256 of the request body.

The order of steps inside the transaction is guarded behaviourally by the integration tests
(concurrency and no-partial-write tests on the real database).
"""

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

import pytest

from firm_payments.application.dto import (
    BulkPaymentResult,
    CreatedPayment,
    Denial,
    MakeBulkPaymentCommand,
)
from firm_payments.application.make_bulk_payment import denial_for, request_hash
from firm_payments.domain.errors import (
    BalanceLimitExceeded,
    DomainError,
    InsufficientFunds,
    InvalidAmount,
    SelfPayment,
    UnknownFirm,
)
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import MAX_BALANCE_CENTS, Money
from firm_payments.domain.transfer import PaymentOrder, TransferPlan

if TYPE_CHECKING:
    from tests.unit.conftest import FakeUseCase

KEY = "7d9e2f4a-1c3b-4e5d-8f6a-9b0c1d2e3f4a"
PAYER = Firm(7, UUID("00000000-0000-4000-8000-000000000007"), Money(1_000_000))
HIGH_PAYEE = Firm(12, UUID("00000000-0000-4000-8000-000000000012"), Money(500))
LOW_PAYEE = Firm(3, UUID("00000000-0000-4000-8000-000000000003"), Money(0))
NEAR_LIMIT = Firm(9, UUID("00000000-0000-4000-8000-000000000009"), Money(MAX_BALANCE_CENTS - 500))
MISSING = UUID("00000000-0000-4000-8000-0000000000ee")
MISSING_PAYER = UUID("00000000-0000-4000-8000-0000000000dd")
EXISTING = (PAYER, HIGH_PAYEE, LOW_PAYEE, NEAR_LIMIT)
ORDERS = (
    PaymentOrder(HIGH_PAYEE.uuid, Money(30_000), "Overflow work"),
    PaymentOrder(LOW_PAYEE.uuid, Money(1), "One cent"),
    PaymentOrder(HIGH_PAYEE.uuid, Money(580_050), "Amended returns"),
)
COMMAND = MakeBulkPaymentCommand(idempotency_key=KEY, payer_uuid=PAYER.uuid, orders=ORDERS)
EXPECTED_PLAN = TransferPlan(
    payer=PAYER,
    orders=ORDERS,
    total=Money(610_051),
    new_balances=((3, 1), (7, 389_949), (12, 610_550)),
)
STORED_RESULT = BulkPaymentResult(
    bulk_payment_id=UUID("0b6f3c1e-5d2a-4f8b-9c71-2e4d6a8f1b30"),
    payer_uuid=PAYER.uuid,
    total=Money(610_051),
    payments=(
        CreatedPayment(41, HIGH_PAYEE.uuid, Money(30_000), "Overflow work"),
        CreatedPayment(42, LOW_PAYEE.uuid, Money(1), "One cent"),
        CreatedPayment(43, HIGH_PAYEE.uuid, Money(580_050), "Amended returns"),
    ),
    created_at=datetime(2026, 12, 4, 10, 15, 30, 123456, tzinfo=UTC),
)
"""What the fake transfer port returns for ``EXPECTED_PLAN`` (``fake_result``)."""

UNKNOWN_FIRM = Denial("unknown_firm", "The paying firm or a receiving firm does not exist.")
SELF_PAYMENT = Denial("self_payment", "A firm cannot pay itself.")
INSUFFICIENT_FUNDS = Denial(
    "insufficient_funds",
    "The paying firm does not have enough funds for all payments in the request.",
)
BALANCE_LIMIT = Denial(
    "balance_limit_exceeded", "A receiving firm's balance would exceed the allowed limit."
)


class InjectedFailure(Exception):
    """A failure injected by the test (not a subclass of anything production code raises)."""


class NotADenial(DomainError):
    """A domain error that is not one of the four business denials."""


def pay(payee_uuid: UUID, cents: int, description: str = "Payment") -> PaymentOrder:
    """One payment order of ``cents`` to ``payee_uuid``."""
    return PaymentOrder(payee_uuid, Money(cents), description)


# --- execute: accepted request -------------------------------------------------------------


def test_accepted_request_writes_the_planned_transfer_saves_the_result_and_commits_once(
    fake_use_case: "FakeUseCase",
) -> None:
    """AC-1: the planned balances and transfer are written under the key, the result is saved
    under the key and returned, and the one transaction commits once."""
    # Given a payer that can afford the request and a new idempotency key
    use_case, recorded = fake_use_case(*EXISTING)

    # When the use case executes the command
    outcome = use_case.execute(COMMAND)

    # Then it claimed the key with the request's hash, returns the written result and saved it
    # under the key
    assert recorded.claimed == [(KEY, request_hash(COMMAND))]
    assert outcome == STORED_RESULT
    assert recorded.saved == {KEY: STORED_RESULT}
    # And it locked the payer and every payee, set the planned balances, wrote the plan once
    assert recorded.locked == [frozenset({PAYER.uuid, HIGH_PAYEE.uuid, LOW_PAYEE.uuid})]
    assert recorded.balances_set == [((3, 1), (7, 389_949), (12, 610_550))]
    assert recorded.transfers == [(EXPECTED_PLAN, KEY)]
    # And it committed exactly once
    assert recorded.commits == 1


def test_lock_covers_the_payer_and_each_distinct_payee_once(
    fake_use_case: "FakeUseCase",
) -> None:
    """Several payments to one payee lock that firm once, with the payer; the payee is credited
    with their sum."""
    use_case, recorded = fake_use_case(*EXISTING)
    command = MakeBulkPaymentCommand(
        "same-payee", PAYER.uuid, (pay(HIGH_PAYEE.uuid, 100), pay(HIGH_PAYEE.uuid, 200))
    )

    use_case.execute(command)

    assert recorded.locked == [frozenset({PAYER.uuid, HIGH_PAYEE.uuid})]
    assert recorded.balances_set == [((7, 999_700), (12, 800))]


def test_failure_while_writing_propagates_and_nothing_is_committed(
    fake_use_case: "FakeUseCase",
) -> None:
    # Given a transfer port that fails while writing
    use_case, recorded = fake_use_case(*EXISTING, failure=InjectedFailure("disk full"))

    # When the use case executes, Then the error propagates unchanged
    with pytest.raises(InjectedFailure, match="disk full"):
        use_case.execute(COMMAND)

    # And nothing was committed and no outcome was saved
    assert recorded.commits == 0
    assert recorded.saved == {}
    assert recorded.transfers == []


# --- execute: denied request ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("payer_uuid", "orders", "expected"),
    [
        pytest.param(
            PAYER.uuid,
            (pay(HIGH_PAYEE.uuid, 100), pay(LOW_PAYEE.uuid, 100), pay(MISSING, 1, "Last")),
            UNKNOWN_FIRM,
            id="AC-7 / AC-9 last payee unknown",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(HIGH_PAYEE.uuid, 100), pay(PAYER.uuid, 100, "To myself")),
            SELF_PAYMENT,
            id="AC-8 self-payment among others",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(HIGH_PAYEE.uuid, 500_000), pay(LOW_PAYEE.uuid, 500_001)),
            INSUFFICIENT_FUNDS,
            id="AC-2 one cent more than the balance",
        ),
        pytest.param(
            PAYER.uuid,
            (pay(NEAR_LIMIT.uuid, 300), pay(NEAR_LIMIT.uuid, 201)),
            BALANCE_LIMIT,
            id="AC-13 two credits sum one cent over the limit",
        ),
    ],
)
def test_denied_request_saves_the_denial_commits_and_writes_nothing(
    fake_use_case: "FakeUseCase",
    payer_uuid: UUID,
    orders: tuple[PaymentOrder, ...],
    expected: Denial,
) -> None:
    """AC-2 / AC-7 / AC-8 / AC-9 / AC-13: the denial is saved under the key and committed; no
    balance is set and no transfer is written; the denial is returned."""
    # Given a request denied by a business rule
    use_case, recorded = fake_use_case(*EXISTING)
    command = MakeBulkPaymentCommand("denied-request", payer_uuid, orders)

    # When the use case executes it
    outcome = use_case.execute(command)

    # Then the denial is returned, saved under the key and committed once
    assert outcome == expected
    assert recorded.saved == {"denied-request": expected}
    assert recorded.commits == 1
    # And no money moved
    assert recorded.balances_set == []
    assert recorded.transfers == []


# --- denial_for ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(UnknownFirm((MISSING,)), UNKNOWN_FIRM, id="unknown firm"),
        pytest.param(UnknownFirm((MISSING_PAYER, MISSING)), UNKNOWN_FIRM, id="two unknown"),
        pytest.param(SelfPayment(PAYER.uuid), SELF_PAYMENT, id="self-payment"),
        pytest.param(
            InsufficientFunds(balance=Money(1), total=Money(2)),
            INSUFFICIENT_FUNDS,
            id="insufficient funds",
        ),
        pytest.param(BalanceLimitExceeded(NEAR_LIMIT.uuid), BALANCE_LIMIT, id="balance limit"),
    ],
)
def test_maps_each_business_denial_to_its_code_and_fixed_message(
    error: DomainError, expected: Denial
) -> None:
    """AC-2 / AC-7 / AC-8 / AC-13: each denial error -> ``Denial(code, fixed message)``; the
    message never names the uuids or amounts the error carries."""
    assert denial_for(error) == expected


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(InvalidAmount("1.234", "too many decimals"), id="invalid amount"),
        pytest.param(DomainError("generic"), id="base domain error"),
        pytest.param(NotADenial("other"), id="other domain error subclass"),
    ],
)
def test_still_refuses_to_map_an_error_that_is_not_a_business_denial(error: DomainError) -> None:
    """A non-denial error is a programming mistake -> ``TypeError``."""
    with pytest.raises(TypeError):
        denial_for(error)


# --- request_hash: canonical and stable ----------------------------------------------------


def test_request_hash_is_a_sha256_hex_digest() -> None:
    """Lowercase hex, 64 characters."""
    digest = request_hash(COMMAND)

    assert len(digest) == 64
    assert set(digest) <= set("0123456789abcdef")


def test_request_hash_is_the_same_for_equal_requests_built_separately() -> None:
    """A retry of the same parsed request hashes identically (no object identity)."""
    rebuilt = MakeBulkPaymentCommand(
        KEY,
        UUID(str(PAYER.uuid).upper()),
        tuple(PaymentOrder(o.payee_uuid, Money(o.amount.cents), o.description) for o in ORDERS),
    )

    assert request_hash(rebuilt) == request_hash(COMMAND)


def test_request_hash_ignores_the_idempotency_key() -> None:
    """A new key with the same body hashes the same."""
    other_key = MakeBulkPaymentCommand("other-key_123", PAYER.uuid, ORDERS)

    assert request_hash(other_key) == request_hash(COMMAND)


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param(MakeBulkPaymentCommand(KEY, LOW_PAYEE.uuid, ORDERS), id="another payer"),
        pytest.param(
            MakeBulkPaymentCommand(
                KEY,
                PAYER.uuid,
                (PaymentOrder(HIGH_PAYEE.uuid, Money(30_001), "Overflow work"), *ORDERS[1:]),
            ),
            id="another amount",
        ),
        pytest.param(
            MakeBulkPaymentCommand(
                KEY,
                PAYER.uuid,
                (PaymentOrder(LOW_PAYEE.uuid, Money(30_000), "Overflow work"), *ORDERS[1:]),
            ),
            id="another payee",
        ),
        pytest.param(
            MakeBulkPaymentCommand(
                KEY,
                PAYER.uuid,
                (PaymentOrder(HIGH_PAYEE.uuid, Money(30_000), "Overflow work "), *ORDERS[1:]),
            ),
            id="description with a trailing space",
        ),
        pytest.param(
            MakeBulkPaymentCommand(KEY, PAYER.uuid, (ORDERS[1], ORDERS[0], ORDERS[2])),
            id="payments in another order",
        ),
        pytest.param(
            MakeBulkPaymentCommand(KEY, PAYER.uuid, ORDERS[:2]),
            id="one payment fewer",
        ),
        pytest.param(
            MakeBulkPaymentCommand(KEY, PAYER.uuid, (*ORDERS, ORDERS[0])),
            id="a repeated payment",
        ),
    ],
)
def test_request_hash_changes_when_any_part_of_the_request_changes(
    changed: MakeBulkPaymentCommand,
) -> None:
    """A different body under the same key must be detectable (basis of the 409)."""
    assert request_hash(changed) != request_hash(COMMAND)


def test_request_hash_does_not_confuse_field_boundaries() -> None:
    """Canonical JSON: moving text between two descriptions is a different request."""
    first = MakeBulkPaymentCommand(
        KEY,
        PAYER.uuid,
        (
            PaymentOrder(HIGH_PAYEE.uuid, Money(100), 'a","b'),
            PaymentOrder(HIGH_PAYEE.uuid, Money(100), "c"),
        ),
    )
    second = MakeBulkPaymentCommand(
        KEY,
        PAYER.uuid,
        (
            PaymentOrder(HIGH_PAYEE.uuid, Money(100), "a"),
            PaymentOrder(HIGH_PAYEE.uuid, Money(100), 'b","c'),
        ),
    )

    assert request_hash(first) != request_hash(second)
