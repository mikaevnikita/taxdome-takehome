"""The use case on a key that already exists (AC-14, AC-14a).

Over the fake ports of ``tests/unit/conftest.py`` (``fake_use_case(..., stored=...)``): the key
is already taken, so ``claim`` returns ``False`` and ``get`` returns what the key holds.

- same request hash -> the stored outcome (a 201 result or a 422 denial) is returned as is; no
  firm is locked, no balance set, no transfer written, no outcome saved;
- another request hash -> ``IdempotencyConflict``; nothing is locked, written or saved.

The replayed outcome is the stored one even when the current balances would decide otherwise:
the fake firms are set up so that a fresh decision would differ from the stored outcome.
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
    Outcome,
    StoredOutcome,
)
from firm_payments.application.make_bulk_payment import IdempotencyConflict, request_hash
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder

if TYPE_CHECKING:
    from tests.unit.conftest import FakeUseCase, Recorded

KEY = "replayed-key-1"
PAYER = Firm(7, UUID("00000000-0000-4000-8000-000000000007"), Money(10_000))
PAYEE = Firm(3, UUID("00000000-0000-4000-8000-000000000003"), Money(0))
COMMAND = MakeBulkPaymentCommand(
    idempotency_key=KEY,
    payer_uuid=PAYER.uuid,
    orders=(PaymentOrder(PAYEE.uuid, Money(2_500), "Referral fee"),),
)
OTHER_COMMAND = MakeBulkPaymentCommand(
    idempotency_key=KEY,
    payer_uuid=PAYER.uuid,
    orders=(PaymentOrder(PAYEE.uuid, Money(2_501), "Referral fee"),),
)
STORED_RESULT = BulkPaymentResult(
    bulk_payment_id=UUID("5a0d8e2c-1f3b-4c6d-9e7f-0a1b2c3d4e5f"),
    payer_uuid=PAYER.uuid,
    total=Money(2_500),
    payments=(CreatedPayment(901, PAYEE.uuid, Money(2_500), "Referral fee"),),
    created_at=datetime(2026, 12, 1, 8, 0, 0, 5, tzinfo=UTC),
)
"""A result stored by the first request (ids and time differ from anything the fake writes)."""
INSUFFICIENT_FUNDS = Denial(
    "insufficient_funds",
    "The paying firm does not have enough funds for all payments in the request.",
)


def assert_nothing_done_but_the_claim(recorded: "Recorded") -> None:
    """Only the claim of ``KEY`` happened: no lock, balance, transfer or saved outcome."""
    assert [key for key, _ in recorded.claimed] == [KEY]
    assert recorded.locked == []
    assert recorded.balances_set == []
    assert recorded.transfers == []
    assert recorded.saved == {}


@pytest.mark.parametrize(
    "stored_outcome",
    [
        pytest.param(STORED_RESULT, id="stored 201 result"),
        pytest.param(INSUFFICIENT_FUNDS, id="stored 422 denial although the payer can pay now"),
    ],
)
def test_same_key_and_same_request_returns_the_stored_outcome_and_writes_nothing(
    fake_use_case: "FakeUseCase", stored_outcome: Outcome
) -> None:
    """AC-14: a replay returns exactly the first outcome and moves no money."""
    # Given the key already holds the outcome of the same request
    use_case, recorded = fake_use_case(
        PAYER,
        PAYEE,
        stored={KEY: StoredOutcome(request_hash=request_hash(COMMAND), outcome=stored_outcome)},
    )

    # When the same request is executed again
    outcome = use_case.execute(COMMAND)

    # Then the stored outcome is returned unchanged and nothing else happens
    assert outcome == stored_outcome
    assert recorded.claimed == [(KEY, request_hash(COMMAND))]
    assert_nothing_done_but_the_claim(recorded)


@pytest.mark.parametrize(
    "stored_outcome",
    [
        pytest.param(STORED_RESULT, id="key holds a 201 result"),
        pytest.param(INSUFFICIENT_FUNDS, id="key holds a 422 denial"),
    ],
)
def test_same_key_with_another_request_raises_a_conflict_and_writes_nothing(
    fake_use_case: "FakeUseCase", stored_outcome: Outcome
) -> None:
    """AC-14a: the key reused with a different request -> ``IdempotencyConflict``; nothing is
    locked, written or saved."""
    # Given the key holds the outcome of a request that differs by one cent
    use_case, recorded = fake_use_case(
        PAYER,
        PAYEE,
        stored={
            KEY: StoredOutcome(request_hash=request_hash(OTHER_COMMAND), outcome=stored_outcome)
        },
    )

    # When this request is executed with that key, Then it is a conflict
    with pytest.raises(IdempotencyConflict):
        use_case.execute(COMMAND)

    # And nothing but the claim attempt happened
    assert_nothing_done_but_the_claim(recorded)
