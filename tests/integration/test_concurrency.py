"""Concurrent bulk payments against the real database.

docs/architecture.md section 10, integration. Two service instances, each with its
own engine and pool of 25 connections, share only the database, like two load-balanced
processes. Requests run on a ``concurrent.futures.ThreadPoolExecutor``; a ``threading.Barrier``
(with a timeout) inside every submitted call releases them together so the transactions really
overlap. Every test has a pytest timeout; a deadlock or lock timeout surfaces as an exception
from ``future.result()`` and fails the test.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest

from firm_payments.application.dto import (
    BulkPaymentResult,
    Denial,
    MakeBulkPaymentCommand,
    Outcome,
)
from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder

if TYPE_CHECKING:
    from tests.conftest import CreateFirms, DbState
    from tests.integration.conftest import ServiceInstance

pytestmark = [pytest.mark.integration, pytest.mark.concurrency, pytest.mark.timeout(60)]

POOL_SIZE = 25
BARRIER_SECONDS = 30
INSUFFICIENT_FUNDS = Denial(
    "insufficient_funds",
    "The paying firm does not have enough funds for all payments in the request.",
)


def run_together(
    instances: tuple[MakeBulkPayment, ...], commands: list[MakeBulkPaymentCommand]
) -> list[Outcome]:
    """Execute ``commands`` at the same moment, alternating over ``instances``; outcomes in
    command order. Any exception (deadlock, lock timeout) is re-raised here."""
    barrier = Barrier(len(commands), timeout=BARRIER_SECONDS)

    def call(instance: MakeBulkPayment, command: MakeBulkPaymentCommand) -> Outcome:
        barrier.wait()
        return instance.execute(command)

    with ThreadPoolExecutor(max_workers=len(commands)) as pool:
        futures = [
            pool.submit(call, instances[number % len(instances)], command)
            for number, command in enumerate(commands)
        ]
        return [future.result() for future in futures]


def two_instances(service_instance: "ServiceInstance") -> tuple[MakeBulkPayment, ...]:
    """Two service instances with separate pools."""
    return (service_instance(POOL_SIZE), service_instance(POOL_SIZE))


def command(
    payer_uuid: UUID, *orders: PaymentOrder, key: str | None = None
) -> MakeBulkPaymentCommand:
    """A command with a fresh key unless ``key`` is given."""
    return MakeBulkPaymentCommand(key or f"cc-{uuid4().hex}", payer_uuid, orders)


def test_fifty_concurrent_requests_cannot_overspend_the_payer(
    create_firms: "CreateFirms", service_instance: "ServiceInstance", db_state: "DbState"
) -> None:
    """50 concurrent $100 requests with their own keys from a payer with $1,000
    over two instances -> exactly 10 x 201 and 40 x 422; the payer ends at zero; balance check."""
    # Given a payer with $1,000.00 and one payee
    payer, payee = create_firms(100_000, 0)
    commands = [
        command(payer.uuid, PaymentOrder(payee.uuid, Money(10_000), f"Request {n}"))
        for n in range(50)
    ]

    # When all 50 requests arrive at once
    outcomes = run_together(two_instances(service_instance), commands)

    # Then exactly ten are paid and forty are denied for insufficient funds
    paid = [outcome for outcome in outcomes if isinstance(outcome, BulkPaymentResult)]
    denied = [outcome for outcome in outcomes if not isinstance(outcome, BulkPaymentResult)]
    assert len(paid) == 10
    assert denied == [INSUFFICIENT_FUNDS] * 40
    assert db_state.balances(payer, payee) == [0, 100_000]
    assert len(db_state.payments(payer)) == 10
    assert sorted(row[4] for row in db_state.requests(payer)) == [201] * 10 + [422] * 40
    db_state.assert_balance_check(payer, payee)


def test_requests_in_opposite_directions_never_deadlock(
    create_firms: "CreateFirms", service_instance: "ServiceInstance", db_state: "DbState"
) -> None:
    """A pays B and C while B pays A and C and C pays B and A, all at once,
    touching the same rows in opposite orders -> every request finishes within the timeout
    (here each is affordable, so all 36 are 201); exact balances; balance check."""
    # Given three firms with enough money to pay all their requests before receiving anything
    a, b, c = create_firms(40_000, 40_000, 40_000)
    commands: list[MakeBulkPaymentCommand] = []
    for n in range(12):
        commands += [
            command(
                a.uuid,
                PaymentOrder(b.uuid, Money(1_500), f"A{n}"),
                PaymentOrder(c.uuid, Money(500), f"A{n}"),
            ),
            command(
                b.uuid,
                PaymentOrder(a.uuid, Money(2_000), f"B{n}"),
                PaymentOrder(c.uuid, Money(700), f"B{n}"),
            ),
            command(
                c.uuid,
                PaymentOrder(b.uuid, Money(900), f"C{n}"),
                PaymentOrder(a.uuid, Money(800), f"C{n}"),
            ),
        ]

    # When they all run at once
    outcomes = run_together(two_instances(service_instance), commands)

    # Then none deadlocked or failed: every request was paid, and money is conserved
    assert [type(outcome) for outcome in outcomes] == [BulkPaymentResult] * 36
    assert db_state.balances(a, b, c) == [49_600, 36_400, 34_000]
    assert len(db_state.payments(a, b, c)) == 72
    db_state.assert_balance_check(a, b, c)


def test_concurrent_identical_requests_with_one_key_move_money_once(
    create_firms: "CreateFirms", service_instance: "ServiceInstance", db_state: "DbState"
) -> None:
    """10 concurrent identical requests with one key over two instances -> one
    set of payments, one stored request; all ten get the same 201 outcome."""
    # Given one request, sent ten times at once with one key
    payer, first, second = create_firms(50_000, 0, 0)
    key = f"cc-{uuid4().hex}"
    orders = (
        PaymentOrder(first.uuid, Money(1_000), "Once"),
        PaymentOrder(second.uuid, Money(2_500), "Only once"),
    )
    commands = [command(payer.uuid, *orders, key=key) for _ in range(10)]

    # When they all run at once
    outcomes = run_together(two_instances(service_instance), commands)

    # Then every caller gets the same 201 outcome and money moved once
    first_outcome = outcomes[0]
    assert isinstance(first_outcome, BulkPaymentResult)
    assert outcomes == [first_outcome] * 10
    assert first_outcome.total == Money(3_500)
    assert db_state.balances(payer, first, second) == [46_500, 1_000, 2_500]
    assert [p[0] for p in db_state.payments(payer)] == [p.id for p in first_outcome.payments]
    assert [(row[1], row[4]) for row in db_state.requests(payer)] == [(key, 201)]
    db_state.assert_balance_check(payer, first, second)
