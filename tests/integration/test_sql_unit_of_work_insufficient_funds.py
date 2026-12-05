"""An insufficient-funds denial on the real database (AC-2, AC-9).

Covers, as the service account ``app``:
- ``get`` reads a saved ``Denial`` back as an equal value (``SqlIdempotencyRepository``
  contract);
- the use case wired to ``SqlUnitOfWork``: a denied request commits only its idempotency key with
  the denial outcome; no bulk payment, payment, ledger entry or balance change;
- concurrent requests from one payer are decided on the locked balance: the ones the balance
  covers are accepted, the rest are denied, no balance goes negative and money is conserved.

The stored JSON shape of a denial is not fixed by the design beyond carrying the denial's
``code`` and ``message``; the tests check exactly those two members. Committed state is read as
the owner through ``db_state`` (``tests/conftest.py``).
"""

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from sqlalchemy import Engine

from firm_payments.application.dto import (
    BulkPaymentResult,
    Denial,
    MakeBulkPaymentCommand,
    Outcome,
    StoredOutcome,
)
from firm_payments.application.make_bulk_payment import MakeBulkPayment, request_hash
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder
from firm_payments.infrastructure.unit_of_work import SqlUnitOfWork

if TYPE_CHECKING:
    from tests.conftest import DbState

pytestmark = pytest.mark.integration

INSUFFICIENT_FUNDS = Denial(
    "insufficient_funds",
    "The paying firm does not have enough funds for all payments in the request.",
)
CreateFirms = Callable[..., tuple[Firm, ...]]


def new_key() -> str:
    """A fresh idempotency key in the allowed alphabet."""
    return f"t2-{uuid4().hex}"


# --- the idempotency repository round trip for a denial -----------------------------------


@pytest.mark.timeout(30)
def test_a_saved_denial_is_read_back_as_an_equal_denial(
    migrated_database: None, app_engine: Engine
) -> None:
    """``SqlIdempotencyRepository`` contract: outcomes read back as equal ``Outcome`` values."""
    key = new_key()
    with SqlUnitOfWork(app_engine) as uow:
        uow.idempotency.claim(key, "hash-2")
        uow.idempotency.save_outcome(key, INSUFFICIENT_FUNDS)
        uow.commit()

    with SqlUnitOfWork(app_engine) as uow:
        stored = uow.idempotency.get(key)

    assert stored == StoredOutcome(request_hash="hash-2", outcome=INSUFFICIENT_FUNDS)
    assert isinstance(stored.outcome, Denial)


# --- the use case end to end on SqlUnitOfWork ----------------------------------------------


@pytest.mark.timeout(30)
def test_use_case_denies_100_dollars_and_1_cent_and_stores_only_the_denial(
    use_case: MakeBulkPayment, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-2 / AC-9: $100.00 paying $50.00 + $50.01 -> denial; only the key is stored."""
    # Given a payer with $100.00 and two payees
    payer, first, second = create_firms(10_000, 0, 250)
    key = new_key()
    command = MakeBulkPaymentCommand(
        key,
        payer.uuid,
        (
            PaymentOrder(first.uuid, Money(5_000), "Half"),
            PaymentOrder(second.uuid, Money(5_001), "Half and a cent"),
        ),
    )

    # When the use case executes it on the real database
    outcome = use_case.execute(command)

    # Then the request is denied for insufficient funds
    assert outcome == INSUFFICIENT_FUNDS

    # And no balance changed and no bulk payment, payment or ledger entry was written
    assert db_state.balances(payer, first, second) == [10_000, 0, 250]
    assert db_state.rows_written_for(payer, first, second) == (0, 0, 0)
    assert db_state.bulk_payment_count(key) == 0

    # And the key is committed with the request hash and the denial as its outcome
    [(stored_hash, stored_outcome)] = db_state.stored_key(key)
    assert stored_hash == request_hash(command)
    assert stored_outcome["code"] == "insufficient_funds"
    assert stored_outcome["message"] == INSUFFICIENT_FUNDS.message


# --- concurrency: the funds check runs on the locked balance -------------------------------


@pytest.mark.concurrency
@pytest.mark.timeout(60)
def test_concurrent_requests_never_spend_more_than_the_payer_balance(
    use_case: MakeBulkPayment, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """Five parallel $30.00 requests from $100.00 -> 3 paid, 2 denied."""
    # Given a payer with $100.00 and five payees, one per request
    payer, *payees = create_firms(10_000, 0, 0, 0, 0, 0)
    commands = [
        MakeBulkPaymentCommand(
            new_key(), payer.uuid, (PaymentOrder(payee.uuid, Money(3_000), "Thirty dollars"),)
        )
        for payee in payees
    ]

    # When all five are released together by a barrier, each in its own transaction
    start = threading.Barrier(len(commands), timeout=20)

    def run(command: MakeBulkPaymentCommand) -> Outcome:
        start.wait()
        return use_case.execute(command)

    with ThreadPoolExecutor(max_workers=len(commands)) as pool:
        futures = [pool.submit(run, command) for command in commands]
        outcomes: list[Outcome] = [future.result(timeout=30) for future in futures]

    # Then exactly three are accepted and two are denied for insufficient funds
    accepted = [o for o in outcomes if isinstance(o, BulkPaymentResult)]
    denied = [o for o in outcomes if isinstance(o, Denial)]
    assert len(accepted) == 3
    assert denied == [INSUFFICIENT_FUNDS, INSUFFICIENT_FUNDS]

    # And the payer is at $10.00, each paid payee got $30.00, each denied payee nothing
    expected_payees = [3_000 if isinstance(o, BulkPaymentResult) else 0 for o in outcomes]
    assert db_state.balances(payer, *payees) == [1_000, *expected_payees]

    # And only the accepted requests wrote rows; every firm reconciles, money is conserved
    assert db_state.rows_written_for(payer, *payees) == (3, 3, 6)
    for command, outcome in zip(commands, outcomes, strict=True):
        expected_bulk = 1 if isinstance(outcome, BulkPaymentResult) else 0
        assert db_state.bulk_payment_count(command.idempotency_key) == expected_bulk
        [(_, stored_outcome)] = db_state.stored_key(command.idempotency_key)
        assert stored_outcome is not None
    assert db_state.unreconciled_firms(payer, *payees) == []
    assert sum(db_state.balances(payer, *payees)) == 10_000
