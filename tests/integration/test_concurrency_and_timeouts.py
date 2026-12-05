"""Concurrency across instances and bounded waiting on the real database (AC-10, AC-11).

Each "instance" is a ``MakeBulkPayment`` on its own engine built by ``create_db_engine``
(``service_engine`` fixture): its own connection pool and the service's per-connection
``lock_timeout = 2s`` / ``statement_timeout = 5s``. Nothing is shared between instances but the
database. Concurrent requests are released together by a ``threading.Barrier`` inside the
submitted callable, so they really overlap.

- AC-10: 50 concurrent $100.00 requests from a $1,000.00 payer over two instances -> exactly 10
  accepted, 40 denied ``insufficient_funds``; payer at $0.00; only the accepted ones wrote rows.
- AC-11: many concurrent A->B and B->A requests, and requests that list shared payees in
  opposite orders, all finish with a result or a denial (no deadlock, no timeout); balances and
  ledger agree; money is conserved.
- A payer row held locked by another transaction, an exhausted pool or an unreachable database
  -> ``ServiceBusy`` after a bounded wait; nothing is written and the key is not consumed (the
  same command succeeds afterwards). A ``CHECK`` violation is not ``ServiceBusy``: see
  ``tests/api/test_internal_errors.py`` (real ``CHECK`` violation -> 500).
- A statement cancelled by the service's ``statement_timeout`` (SQLSTATE ``57014``) and a request
  aborted as a deadlock victim (``40P01``) -> ``ServiceBusy``; nothing is written and the key is
  not consumed.
"""

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from functools import partial
from typing import TYPE_CHECKING
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import Engine, make_url, text
from sqlalchemy.exc import OperationalError

from firm_payments.application.dto import (
    BulkPaymentResult,
    Denial,
    MakeBulkPaymentCommand,
    Outcome,
)
from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.application.ports import ServiceBusy
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder
from firm_payments.infrastructure.repositories import (
    SqlIdempotencyRepository,
    service_busy_on_database_contention,
)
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
BARRIER_TIMEOUT_SECONDS = 30
RESULT_TIMEOUT_SECONDS = 60
LOCK_TIMEOUT_SECONDS = 2.0
"""``lock_timeout`` and pool timeout of the service."""
STATEMENT_TIMEOUT_SECONDS = 5.0


def new_key() -> str:
    """A fresh idempotency key in the allowed alphabet."""
    return f"t6-{uuid4().hex}"


def pay(payee: Firm, cents: int, description: str = "Payment") -> PaymentOrder:
    """One payment order of ``cents`` to ``payee``."""
    return PaymentOrder(payee.uuid, Money(cents), description)


def instances(service_engine: "ServiceEngine", count: int, pool_size: int) -> list[MakeBulkPayment]:
    """``count`` service instances, each with its own engine and pool of ``pool_size``."""
    return [
        MakeBulkPayment(partial(SqlUnitOfWork, service_engine(pool_size))) for _ in range(count)
    ]


def run_together(
    calls: list[tuple[MakeBulkPayment, MakeBulkPaymentCommand]],
) -> list[Outcome]:
    """Run every ``(instance, command)`` in its own thread, all released by one barrier;
    return the outcomes in call order. Any exception (deadlock, timeout) fails the test."""
    start = threading.Barrier(len(calls), timeout=BARRIER_TIMEOUT_SECONDS)

    def run(instance: MakeBulkPayment, command: MakeBulkPaymentCommand) -> Outcome:
        start.wait()
        return instance.execute(command)

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        futures = [pool.submit(run, instance, command) for instance, command in calls]
        return [future.result(timeout=RESULT_TIMEOUT_SECONDS) for future in futures]


# --- AC-10: no overspending under concurrency across instances ------------------------------


@pytest.mark.concurrency
@pytest.mark.timeout(120)
def test_fifty_concurrent_100_dollar_requests_from_1000_dollars_pay_exactly_ten(
    service_engine: "ServiceEngine", create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-10: exactly 10 x 201 and 40 x 422; payer at $0.00."""
    # Given a payer with $1,000.00, five payees and two instances
    payer, *payees = create_firms(100_000, 0, 0, 0, 0, 0)
    two = instances(service_engine, count=2, pool_size=25)
    commands = [
        MakeBulkPaymentCommand(
            new_key(), payer.uuid, (pay(payees[index % 5], 10_000, f"Request {index}"),)
        )
        for index in range(50)
    ]

    # When 50 requests of $100.00 start together, spread over both instances
    outcomes = run_together([(two[index % 2], c) for index, c in enumerate(commands)])

    # Then exactly ten are accepted and forty are denied for insufficient funds
    accepted = [o for o in outcomes if isinstance(o, BulkPaymentResult)]
    assert len(accepted) == 10
    assert [o for o in outcomes if not isinstance(o, BulkPaymentResult)] == [
        INSUFFICIENT_FUNDS
    ] * 40

    # And the payer is at $0.00; each payee got $100.00 per accepted request addressed to it
    expected_payees = [0] * 5
    for index, outcome in enumerate(outcomes):
        if isinstance(outcome, BulkPaymentResult):
            expected_payees[index % 5] += 10_000
    assert db_state.balances(payer, *payees) == [0, *expected_payees]

    # And only accepted requests wrote rows; every firm reconciles
    assert db_state.rows_written_for(payer, *payees) == (10, 10, 20)
    for command, outcome in zip(commands, outcomes, strict=True):
        expected_bulk = 1 if isinstance(outcome, BulkPaymentResult) else 0
        assert db_state.bulk_payment_count(command.idempotency_key) == expected_bulk
    assert db_state.unreconciled_firms(payer, *payees) == []


# --- AC-11: opposite directions never deadlock ---------------------------------------------


@pytest.mark.concurrency
@pytest.mark.timeout(120)
def test_concurrent_transfers_in_opposite_directions_all_finish_and_balances_agree(
    service_engine: "ServiceEngine", create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-11: 20 x A->B and 20 x B->A of $60.00 between firms with $100.00 each, released
    together on two instances -> every request ends with 201 or ``insufficient_funds``; the
    balances follow exactly from the accepted ones."""
    # Given firms A and B with $100.00 each
    first, second = create_firms(10_000, 10_000)
    two = instances(service_engine, count=2, pool_size=20)
    commands = [
        MakeBulkPaymentCommand(
            new_key(),
            (first if index % 2 == 0 else second).uuid,
            (pay(second if index % 2 == 0 else first, 6_000, f"Transfer {index}"),),
        )
        for index in range(40)
    ]

    # When all forty start together (A->B on even, B->A on odd indexes)
    outcomes = run_together([(two[index % 2], c) for index, c in enumerate(commands)])

    # Then each one finished with a result or a funds denial (no deadlock, no timeout)
    assert all(isinstance(o, BulkPaymentResult) or o == INSUFFICIENT_FUNDS for o in outcomes), (
        outcomes
    )
    first_to_second = sum(isinstance(o, BulkPaymentResult) for o in outcomes[0::2])
    second_to_first = sum(isinstance(o, BulkPaymentResult) for o in outcomes[1::2])
    moved = 6_000 * (second_to_first - first_to_second)

    # And balances, rows and ledger agree with exactly the accepted transfers
    assert db_state.balances(first, second) == [10_000 + moved, 10_000 - moved]
    accepted = first_to_second + second_to_first
    assert accepted >= 1
    assert db_state.rows_written_for(first, second) == (accepted, accepted, 2 * accepted)
    assert db_state.unreconciled_firms(first, second) == []


@pytest.mark.concurrency
@pytest.mark.timeout(120)
def test_requests_listing_shared_payees_in_opposite_orders_never_deadlock(
    service_engine: "ServiceEngine", create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-11: three firms each pay the two others, half of the requests listing the payees in
    reverse order, 30 at once -> all 30 accepted; every firm paid and received $200.00, so every
    balance is back at $1,000.00 (rows are locked in id order, not request order)."""
    # Given three firms with $1,000.00 each
    ring = create_firms(100_000, 100_000, 100_000)
    two = instances(service_engine, count=2, pool_size=15)
    commands: list[MakeBulkPaymentCommand] = []
    for round_number in range(10):
        for position, payer in enumerate(ring):
            later, earlier = ring[(position + 1) % 3], ring[(position + 2) % 3]
            payees = (later, earlier) if round_number % 2 == 0 else (earlier, later)
            commands.append(
                MakeBulkPaymentCommand(
                    new_key(), payer.uuid, tuple(pay(payee, 1_000) for payee in payees)
                )
            )

    # When the thirty requests start together on two instances
    outcomes = run_together([(two[index % 2], c) for index, c in enumerate(commands)])

    # Then all are accepted and every firm ends where it started
    assert all(isinstance(o, BulkPaymentResult) for o in outcomes), outcomes
    assert db_state.balances(*ring) == [100_000, 100_000, 100_000]
    assert db_state.rows_written_for(*ring) == (30, 60, 90)
    assert db_state.unreconciled_firms(*ring) == []


# --- bounded waiting -> ServiceBusy, nothing written, key free -------------------------------


@pytest.mark.concurrency
@pytest.mark.timeout(60)
def test_payer_row_locked_elsewhere_gets_service_busy_after_the_lock_timeout(
    service_engine: "ServiceEngine",
    owner_engine: Engine,
    create_firms: CreateFirms,
    db_state: "DbState",
) -> None:
    """AC-14b: a payer row held by another transaction -> ``ServiceBusy`` after the 2 s lock
    timeout (before the 5 s statement timeout); nothing is written, the key is not consumed, and
    the same command succeeds once the lock is released."""
    # Given a payer whose row another transaction holds locked
    payer, payee = create_firms(10_000, 0)
    instance = instances(service_engine, count=1, pool_size=2)[0]
    command = MakeBulkPaymentCommand(new_key(), payer.uuid, (pay(payee, 2_500, "Blocked"),))
    with owner_engine.connect() as holder:
        holder_tx = holder.begin()
        holder.execute(
            text("SELECT id FROM firms WHERE id = :id FOR UPDATE"), {"id": payer.id}
        ).all()

        # When the request runs while the lock is held
        started = time.monotonic()
        with pytest.raises(ServiceBusy):
            instance.execute(command)
        waited = time.monotonic() - started
        holder_tx.rollback()

    # Then it gave up after the lock timeout, not earlier and not at the statement timeout
    assert LOCK_TIMEOUT_SECONDS - 0.5 <= waited < STATEMENT_TIMEOUT_SECONDS - 0.5
    # And nothing was written and the key was not consumed
    assert db_state.balances(payer, payee) == [10_000, 0]
    assert db_state.rows_written_for(payer, payee) == (0, 0, 0)
    assert db_state.stored_key(command.idempotency_key) == []

    # And the same command is processed normally afterwards
    assert isinstance(instance.execute(command), BulkPaymentResult)
    assert db_state.balances(payer, payee) == [7_500, 2_500]


@pytest.mark.timeout(60)
def test_exhausted_connection_pool_gets_service_busy_and_nothing_changes(
    service_engine: "ServiceEngine", create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """No free pooled connection within the pool timeout -> ``ServiceBusy``; nothing is
    written; once a connection is free the same command succeeds."""
    # Given an instance whose only pooled connection is taken
    payer, payee = create_firms(10_000, 0)
    engine = service_engine(1)
    instance = MakeBulkPayment(partial(SqlUnitOfWork, engine))
    command = MakeBulkPaymentCommand(new_key(), payer.uuid, (pay(payee, 1_000, "Pool"),))
    # When a request needs a connection, Then it is busy
    with engine.connect(), pytest.raises(ServiceBusy):
        instance.execute(command)

    # And nothing was written and the key is free
    assert db_state.balances(payer, payee) == [10_000, 0]
    assert db_state.stored_key(command.idempotency_key) == []
    # And with the connection back in the pool the same command succeeds
    assert isinstance(instance.execute(command), BulkPaymentResult)
    assert db_state.balances(payer, payee) == [9_000, 1_000]


@pytest.mark.timeout(60)
def test_unreachable_database_gets_service_busy(
    service_engine: "ServiceEngine", app_database_url: str
) -> None:
    """A database that cannot be reached -> ``ServiceBusy`` (retryable), not an internal
    error."""
    # Given an instance pointed at a port where no database listens
    unreachable = (
        make_url(app_database_url)
        .set(host="127.0.0.1", port=1)
        .render_as_string(hide_password=False)
    )
    instance = MakeBulkPayment(partial(SqlUnitOfWork, service_engine(1, unreachable)))
    command = MakeBulkPaymentCommand(new_key(), uuid4(), (PaymentOrder(uuid4(), Money(1), "X"),))

    # When a request runs, Then it is busy
    with pytest.raises(ServiceBusy):
        instance.execute(command)


@pytest.mark.timeout(30)
def test_service_connections_carry_the_lock_statement_and_idle_timeouts(
    service_engine: "ServiceEngine",
) -> None:
    """Every connection of the service engine has ``lock_timeout`` 2s, ``statement_timeout`` 5s
    and ``idle_in_transaction_session_timeout`` 10s (the statement timeout cannot be provoked
    through the ports; this pins that it is in force)."""
    with service_engine(1).connect() as conn:
        settings = [
            conn.execute(text(f"SHOW {name}")).scalar_one()
            for name in (
                "lock_timeout",
                "statement_timeout",
                "idle_in_transaction_session_timeout",
            )
        ]

    assert settings == ["2s", "5s", "10s"]


# --- statement timeout and deadlock on the real database -> ServiceBusy ---------------------

STATEMENT_TIMEOUT_SQLSTATE = "57014"
DEADLOCK_SQLSTATE = "40P01"
REQUEST_BLOCKED_SECONDS = 0.5
"""How long the test lets a request run before it counts as waiting for a row lock."""
CLAIM_KEY = text(
    "INSERT INTO idempotency_keys (key, request_hash) VALUES (:key, :hash) "
    "ON CONFLICT (key) DO NOTHING RETURNING key"
)


def database_sqlstate(busy: ServiceBusy) -> str | None:
    """The SQLSTATE of the database error chained to ``busy`` (``None`` if there is none)."""
    cause = busy.__cause__
    assert isinstance(cause, OperationalError), repr(cause)
    assert isinstance(cause.orig, psycopg.Error), repr(cause.orig)
    return cause.orig.sqlstate


@pytest.mark.timeout(60)
def test_statement_cancelled_by_the_service_statement_timeout_is_busy_and_writes_nothing(
    service_engine: "ServiceEngine", db_state: "DbState"
) -> None:
    """A statement that outlives the service's ``statement_timeout`` (5 s) is cancelled by the
    database (SQLSTATE ``57014``) and surfaces as ``ServiceBusy`` (503 ``service_busy``, mapped
    in ``tests/api/test_service_busy.py``); the key the same transaction had claimed is not
    stored. Through the ports no statement can run that long without a lock wait (the 2 s
    ``lock_timeout`` fires first), so the slow statement runs on a service connection inside
    ``service_busy_on_database_contention``, the translation every repository statement uses."""
    # Given a service transaction that has already claimed a key
    engine = service_engine(1)
    key = new_key()
    with engine.connect() as conn, conn.begin():
        assert SqlIdempotencyRepository(conn).claim(key, "fix6-statement-timeout") is True

        # When a statement of that transaction runs longer than the statement timeout
        started = time.monotonic()
        with pytest.raises(ServiceBusy) as caught, service_busy_on_database_contention():
            conn.execute(text("SELECT pg_sleep(30)"))
        waited = time.monotonic() - started

    # Then the database cancelled it at the statement timeout and the service is busy
    assert database_sqlstate(caught.value) == STATEMENT_TIMEOUT_SQLSTATE
    assert STATEMENT_TIMEOUT_SECONDS - 0.5 <= waited < STATEMENT_TIMEOUT_SECONDS + 5
    # And the claimed key was rolled back with the transaction
    assert db_state.stored_key(key) == []


@pytest.mark.concurrency
@pytest.mark.timeout(60)
def test_request_chosen_as_deadlock_victim_is_busy_and_writes_nothing(
    service_engine: "ServiceEngine",
    owner_engine: Engine,
    create_firms: CreateFirms,
    db_state: "DbState",
) -> None:
    """A request that has claimed its key and waits for the payer row, while the transaction
    holding that row waits for the same key, is in a deadlock; the database aborts the request
    (SQLSTATE ``40P01``, after ``deadlock_timeout`` and before the 2 s ``lock_timeout``) and the
    use case raises ``ServiceBusy`` (503 ``service_busy``). Nothing of the request is written,
    its key is not consumed, and the same command succeeds afterwards."""
    # Given a payer row held by another transaction
    payer, payee = create_firms(10_000, 0)
    instance = instances(service_engine, count=1, pool_size=2)[0]
    command = MakeBulkPaymentCommand(new_key(), payer.uuid, (pay(payee, 2_500, "Deadlock"),))

    def send() -> Outcome | ServiceBusy:
        try:
            return instance.execute(command)
        except ServiceBusy as busy:
            return busy

    with owner_engine.connect() as other, ThreadPoolExecutor(max_workers=1) as pool:
        other_tx = other.begin()
        other.execute(text("SET LOCAL lock_timeout = '10s'"))
        other.execute(
            text("SELECT id FROM firms WHERE id = :id FOR UPDATE"), {"id": payer.id}
        ).all()

        # When the request claims its key and then waits for the payer row
        request = pool.submit(send)
        with pytest.raises(FutureTimeoutError):
            request.result(timeout=REQUEST_BLOCKED_SECONDS)
        # And the other transaction then claims the request's key (it waits for the request)
        other.execute(CLAIM_KEY, {"key": command.idempotency_key, "hash": "other"}).all()
        outcome = request.result(timeout=RESULT_TIMEOUT_SECONDS)
        other_tx.rollback()

    # Then the request was the deadlock victim and is reported as busy
    assert isinstance(outcome, ServiceBusy), outcome
    assert database_sqlstate(outcome) == DEADLOCK_SQLSTATE
    # And nothing was written and the key is free
    assert db_state.balances(payer, payee) == [10_000, 0]
    assert db_state.rows_written_for(payer, payee) == (0, 0, 0)
    assert db_state.stored_key(command.idempotency_key) == []
    # And the same command is processed normally afterwards
    assert isinstance(instance.execute(command), BulkPaymentResult)
    assert db_state.balances(payer, payee) == [7_500, 2_500]
