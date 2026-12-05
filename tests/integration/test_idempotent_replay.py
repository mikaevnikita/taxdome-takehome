"""Idempotent replay on the real database (AC-14, AC-14a, AC-14b).

The use case runs on ``SqlUnitOfWork`` as the service account ``app``:

- the same key with the same request returns the first outcome (a result with the same ids and
  creation time, or the same denial) and writes nothing; a stored denial stays the answer even
  after the payer has received enough money (ADR 0003);
- the same key with another request raises ``IdempotencyConflict``; nothing changes and the key
  keeps the first request's hash and outcome, so the first request still replays;
- several identical requests with one key, released together by a barrier on engines built like
  the service (``service_engine``: real ``lock_timeout``), move money exactly once; every caller
  gets the same result or ``ServiceBusy`` (retryable), never a second payment;
- two different requests with one key, released together on two instances, give exactly one
  result and one ``IdempotencyConflict``; only the accepted body is written.

Committed state is read as the owner through ``db_state``. Every test has a timeout.
"""

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from firm_payments.application.dto import (
    BulkPaymentResult,
    Denial,
    MakeBulkPaymentCommand,
    Outcome,
)
from firm_payments.application.make_bulk_payment import (
    IdempotencyConflict,
    MakeBulkPayment,
    request_hash,
)
from firm_payments.application.ports import ServiceBusy
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder
from firm_payments.infrastructure.unit_of_work import SqlUnitOfWork

if TYPE_CHECKING:
    from tests.conftest import DbState
    from tests.integration.conftest import ServiceEngine

pytestmark = pytest.mark.integration

CreateFirms = Callable[..., tuple[Firm, ...]]
INSUFFICIENT_FUNDS = Denial(
    "insufficient_funds",
    "The paying firm does not have enough funds for all payments in the request.",
)
SAME_KEY_REQUESTS = 8
BARRIER_TIMEOUT_SECONDS = 20
RESULT_TIMEOUT_SECONDS = 40


def new_key() -> str:
    """A fresh idempotency key in the allowed alphabet."""
    return f"t5-{uuid4().hex}"


def pay(payee: Firm, cents: int, description: str = "Payment") -> PaymentOrder:
    """One payment order of ``cents`` to ``payee``."""
    return PaymentOrder(payee.uuid, Money(cents), description)


# --- AC-14: same key, same request -> the first outcome, no money moves again ---------------


@pytest.mark.timeout(30)
def test_repeated_accepted_request_returns_the_first_result_and_moves_money_once(
    use_case: MakeBulkPayment, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-14: the second execution returns the first result (same bulk payment id, payment ids
    and creation time); balances, payments and ledger changed only once."""
    # Given a request that was accepted once
    payer, first, second = create_firms(10_000, 0, 500)
    key = new_key()
    command = MakeBulkPaymentCommand(
        key, payer.uuid, (pay(first, 2_500, "First"), pay(second, 1_000, "Second"))
    )
    first_outcome = use_case.execute(command)
    assert isinstance(first_outcome, BulkPaymentResult)
    stored_after_first = db_state.stored_key(key)

    # When the same request is executed again with the same key
    replayed = use_case.execute(command)

    # Then the first result is returned as it was
    assert replayed == first_outcome
    # And money moved once: balances, rows and the stored key are those of the first execution
    assert db_state.balances(payer, first, second) == [6_500, 2_500, 1_500]
    assert db_state.rows_written_for(payer, first, second) == (1, 2, 3)
    assert db_state.bulk_payment_count(key) == 1
    assert db_state.stored_key(key) == stored_after_first
    assert db_state.unreconciled_firms(payer, first, second) == []


@pytest.mark.timeout(30)
def test_repeated_denied_request_returns_the_stored_denial_even_after_the_payer_got_funds(
    use_case: MakeBulkPayment, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-14 / ADR 0003: a stored 422 stays the answer for its key; the replay does not
    re-decide on the new balance and moves no money."""
    # Given a request denied for insufficient funds ($50.00 paying $80.00)
    payer, payee, sponsor = create_firms(5_000, 0, 10_000)
    key = new_key()
    command = MakeBulkPaymentCommand(key, payer.uuid, (pay(payee, 8_000, "Too much"),))
    assert use_case.execute(command) == INSUFFICIENT_FUNDS

    # And the payer then receives $50.00 under another key, so $80.00 would now be affordable
    top_up = MakeBulkPaymentCommand(new_key(), sponsor.uuid, (pay(payer, 5_000, "Top up"),))
    assert isinstance(use_case.execute(top_up), BulkPaymentResult)

    # When the denied request is sent again with its key
    replayed = use_case.execute(command)

    # Then the stored denial is returned and nothing moved for it
    assert replayed == INSUFFICIENT_FUNDS
    assert db_state.balances(payer, payee, sponsor) == [10_000, 0, 5_000]
    assert db_state.bulk_payment_count(key) == 0
    [(stored_hash, stored_outcome)] = db_state.stored_key(key)
    assert stored_hash == request_hash(command)
    assert stored_outcome["code"] == "insufficient_funds"


# --- AC-14a: same key, another request -> conflict, nothing changes -----------------------


@pytest.mark.timeout(30)
@pytest.mark.parametrize(
    "first_cents",
    [
        pytest.param(3_000, id="key holds an accepted result"),
        pytest.param(30_000, id="key holds a denial"),
    ],
)
def test_same_key_with_another_request_is_a_conflict_and_changes_nothing(
    first_cents: int,
    use_case: MakeBulkPayment,
    create_firms: CreateFirms,
    db_state: "DbState",
) -> None:
    """AC-14a: another request under a used key raises ``IdempotencyConflict``; no balance, row
    or stored key changes, and the first request still replays its outcome."""
    # Given a key already used by a first request (accepted or denied)
    payer, payee = create_firms(10_000, 0)
    key = new_key()
    first = MakeBulkPaymentCommand(key, payer.uuid, (pay(payee, first_cents, "Fees"),))
    first_outcome = use_case.execute(first)
    balances = db_state.balances(payer, payee)
    rows = db_state.rows_written_for(payer, payee)
    stored = db_state.stored_key(key)

    # When an affordable but different request is sent with the same key
    other = MakeBulkPaymentCommand(key, payer.uuid, (pay(payee, 1_000, "Fees"),))
    with pytest.raises(IdempotencyConflict):
        use_case.execute(other)

    # Then nothing changed
    assert db_state.balances(payer, payee) == balances
    assert db_state.rows_written_for(payer, payee) == rows
    assert db_state.stored_key(key) == stored
    assert stored[0][0] == request_hash(first)

    # And the first request still gets its own outcome back
    assert use_case.execute(first) == first_outcome


# --- AC-14b: identical requests with one key at the same time -> money moves once -----------


@pytest.mark.concurrency
@pytest.mark.timeout(90)
def test_concurrent_identical_requests_with_one_key_move_money_exactly_once(
    service_engine: "ServiceEngine", create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-14b: eight identical requests with one key, released together on two service-like
    instances -> one payment; every caller gets that same result or ``ServiceBusy``
    (retryable), never a second payment or a conflict."""
    # Given a payer with funds and two instances (own pools, service timeouts)
    payer, payee = create_firms(10_000, 0)
    instances = [MakeBulkPayment(partial(SqlUnitOfWork, service_engine(4))) for _ in range(2)]
    command = MakeBulkPaymentCommand(new_key(), payer.uuid, (pay(payee, 4_000, "Once only"),))
    start = threading.Barrier(SAME_KEY_REQUESTS, timeout=BARRIER_TIMEOUT_SECONDS)

    def send(instance: MakeBulkPayment) -> Outcome | ServiceBusy:
        start.wait()
        try:
            return instance.execute(command)
        except ServiceBusy as busy:
            return busy

    # When all requests start at the same moment, spread over both instances
    with ThreadPoolExecutor(max_workers=SAME_KEY_REQUESTS) as pool:
        futures = [pool.submit(send, instances[index % 2]) for index in range(SAME_KEY_REQUESTS)]
        outcomes = [future.result(timeout=RESULT_TIMEOUT_SECONDS) for future in futures]

    # Then every answer is the one accepted result or a retryable busy error
    results = [o for o in outcomes if isinstance(o, BulkPaymentResult)]
    busy = [o for o in outcomes if isinstance(o, ServiceBusy)]
    assert len(results) + len(busy) == SAME_KEY_REQUESTS
    assert results, "at least the request that claimed the key must succeed"
    assert all(result == results[0] for result in results)

    # And money moved exactly once
    assert db_state.balances(payer, payee) == [6_000, 4_000]
    assert db_state.bulk_payment_count(command.idempotency_key) == 1
    assert db_state.rows_written_for(payer, payee) == (1, 1, 2)
    assert db_state.unreconciled_firms(payer, payee) == []


# --- different requests with one key at the same time -> one result, one conflict -----------


@pytest.mark.concurrency
@pytest.mark.timeout(90)
def test_concurrent_different_requests_with_one_key_give_one_result_and_one_conflict(
    service_engine: "ServiceEngine", create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-14a / AC-14b: two different requests with the same key, released together on two
    service-like instances -> exactly one is accepted (201) and the other raises
    ``IdempotencyConflict`` (409, mapped in the API tests); only the accepted body moved money,
    the key stores its hash, and the other body wrote nothing."""
    # Given a payer, two payees and two different requests under one key
    payer, first, second = create_firms(10_000, 0, 0)
    key = new_key()
    commands = (
        MakeBulkPaymentCommand(key, payer.uuid, (pay(first, 3_000, "Body A"),)),
        MakeBulkPaymentCommand(key, payer.uuid, (pay(second, 5_000, "Body B"),)),
    )
    two = [MakeBulkPayment(partial(SqlUnitOfWork, service_engine(2))) for _ in range(2)]
    start = threading.Barrier(2, timeout=BARRIER_TIMEOUT_SECONDS)

    def send(instance: MakeBulkPayment, command: MakeBulkPaymentCommand) -> object:
        start.wait()
        try:
            return instance.execute(command)
        except IdempotencyConflict as conflict:
            return conflict

    # When both start at the same moment, one on each instance
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(send, two[index], commands[index]) for index in range(2)]
        outcomes = [future.result(timeout=RESULT_TIMEOUT_SECONDS) for future in futures]

    # Then exactly one request is accepted and the other is a conflict
    accepted = [index for index in range(2) if isinstance(outcomes[index], BulkPaymentResult)]
    conflicts = [index for index in range(2) if isinstance(outcomes[index], IdempotencyConflict)]
    assert len(accepted) == 1, outcomes
    assert len(conflicts) == 1, outcomes
    winner, loser = commands[accepted[0]], commands[conflicts[0]]
    result = outcomes[accepted[0]]
    assert isinstance(result, BulkPaymentResult)
    assert [payment.payee_uuid for payment in result.payments] == [winner.orders[0].payee_uuid]

    # And only the accepted body moved money and wrote rows
    expected = [7_000, 3_000, 0] if winner is commands[0] else [5_000, 0, 5_000]
    assert db_state.balances(payer, first, second) == expected
    assert db_state.bulk_payment_count(key) == 1
    assert db_state.rows_written_for(payer, first, second) == (1, 1, 2)
    assert db_state.unreconciled_firms(payer, first, second) == []
    [(stored_hash, _outcome)] = db_state.stored_key(key)
    assert stored_hash == request_hash(winner)

    # And afterwards the key still replays the winner and rejects the loser
    assert two[0].execute(winner) == result
    with pytest.raises(IdempotencyConflict):
        two[1].execute(loser)
    assert db_state.balances(payer, first, second) == expected
