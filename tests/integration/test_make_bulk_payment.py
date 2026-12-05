"""``MakeBulkPayment`` through ``SqlUnitOfWork`` on the real test database.

docs/architecture.md section 10, integration. Commands are built directly, except where the
written form of the request matters (the sample uses ``scripts/sample_request.json``, a repeat
compares ``"300"`` with ``"300.00"``): there ``parse_command`` builds them from raw bodies.
Stored rows follow section 5: ``payment_requests.request`` is ``{"payments":
[{"payee_firm_uuid", "amount_cents", "description"}]}`` in request order, ``response`` the exact
body sent.
"""

import json
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine

from firm_payments.application.dto import (
    BulkPaymentResult,
    CreatedPayment,
    Denial,
    MakeBulkPaymentCommand,
)
from firm_payments.application.make_bulk_payment import IdempotencyConflict, MakeBulkPayment
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder, TransferPlan
from firm_payments.infrastructure.repositories import (
    SqlFirmRepository,
    SqlPaymentRepository,
    SqlPaymentRequestRepository,
)
from firm_payments.infrastructure.unit_of_work import SqlUnitOfWork
from firm_payments.interface.routes import parse_command

if TYPE_CHECKING:
    from tests.conftest import CreateFirms, DbState
    from tests.integration.conftest import ServiceEngine

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]

JSON = "application/json"
SAMPLE_REQUEST_FILE = Path(__file__).resolve().parents[2] / "scripts" / "sample_request.json"
INSUFFICIENT_FUNDS = Denial(
    "insufficient_funds",
    "The paying firm does not have enough funds for all payments in the request.",
)
UNKNOWN_FIRM = Denial("unknown_firm", "The paying firm or a receiving firm does not exist.")


def new_key() -> str:
    """A fresh idempotency key in the allowed alphabet."""
    return f"it-{uuid4().hex}"


def pay(payee: Firm | UUID, cents: int, description: str = "Payment") -> PaymentOrder:
    """One payment order of ``cents`` to ``payee`` (a firm or a bare uuid)."""
    payee_uuid = payee.uuid if isinstance(payee, Firm) else payee
    return PaymentOrder(payee_uuid, Money(cents), description)


def stored_request(*orders: PaymentOrder) -> dict[str, Any]:
    """The normalised request JSON that section 5 stores for ``orders``."""
    return {
        "payments": [
            {
                "payee_firm_uuid": str(order.payee_uuid),
                "amount_cents": order.amount.cents,
                "description": order.description,
            }
            for order in orders
        ]
    }


def error_body(denial: Denial) -> dict[str, Any]:
    """The 422 body stored for ``denial``."""
    return {"error": {"code": denial.code, "message": denial.message}}


# --- Sample request -------------------------------------------------------------------------


def test_sample_request_from_the_task_pays_and_leaves_the_task_balances(
    seeded_sample_firms: tuple[Firm, ...], use_case: MakeBulkPayment, db_state: "DbState"
) -> None:
    """The task's seed statement unchanged, then the sample request -> 201; three
    payments linked to one request row (status 201); Pinecrest $36,748.75, Lopez $1,700.75,
    Nair $14,050.50; total $13,251.25."""
    # Given the three firms seeded by the task's statement
    pinecrest, lopez, nair = seeded_sample_firms
    key = new_key()
    command = parse_command(SAMPLE_REQUEST_FILE.read_bytes(), JSON, key)

    # When Pinecrest sends the sample request
    outcome = use_case.execute(command)

    # Then the outcome lists the three stored payments in request order
    assert outcome == BulkPaymentResult(
        payer_uuid=pinecrest.uuid,
        total=Money(1_325_125),
        payments=(
            CreatedPayment(1, nair.uuid, Money(625_000), "Overflow returns, August 2026"),
            CreatedPayment(2, nair.uuid, Money(580_050), "Amended returns, August 2026"),
            CreatedPayment(3, lopez.uuid, Money(120_075), "Bookkeeping cleanup, 3 clients"),
        ),
    )
    # And the balances are those of the task
    assert db_state.balances(pinecrest, lopez, nair) == [3_674_875, 170_075, 1_405_050]
    # And the payments, the request row and its links are stored
    assert db_state.payments(pinecrest) == [
        (1, 1, 3, 625_000, "Overflow returns, August 2026"),
        (2, 1, 3, 580_050, "Amended returns, August 2026"),
        (3, 1, 2, 120_075, "Bookkeeping cleanup, 3 clients"),
    ]
    assert db_state.requests(pinecrest) == [
        (
            1,
            key,
            "bulk",
            stored_request(*command.orders),
            201,
            {
                "payer_firm_uuid": str(pinecrest.uuid),
                "total": "13251.25",
                "payments": [
                    {
                        "id": 1,
                        "payee_firm_uuid": str(nair.uuid),
                        "amount": "6250.00",
                        "description": "Overflow returns, August 2026",
                    },
                    {
                        "id": 2,
                        "payee_firm_uuid": str(nair.uuid),
                        "amount": "5800.50",
                        "description": "Amended returns, August 2026",
                    },
                    {
                        "id": 3,
                        "payee_firm_uuid": str(lopez.uuid),
                        "amount": "1200.75",
                        "description": "Bookkeeping cleanup, 3 clients",
                    },
                ],
            },
        )
    ]
    assert db_state.links(pinecrest, key) == [1, 2, 3]


# --- Insufficient funds ---------------------------------------------------------------------


def test_insufficient_funds_stores_the_denial_and_moves_no_money(
    create_firms: "CreateFirms", use_case: MakeBulkPayment, db_state: "DbState"
) -> None:
    """$100.00 against payments totalling $100.01 -> 422 stored in
    ``payment_requests``; no payment; balances unchanged."""
    # Given a payer with $100.00
    payer, first, second = create_firms(10_000, 0, 500)
    key = new_key()
    orders = (pay(first, 5_000, "Half"), pay(second, 5_001, "Half and a cent"))

    # When it pays $100.01 in total
    outcome = use_case.execute(MakeBulkPaymentCommand(key, payer.uuid, orders))

    # Then the request is denied and only the denial is stored
    assert outcome == INSUFFICIENT_FUNDS
    assert db_state.requests(payer) == [
        (payer.id, key, "bulk", stored_request(*orders), 422, error_body(INSUFFICIENT_FUNDS))
    ]
    assert db_state.payments(payer, first, second) == []
    assert db_state.links(payer, key) == []
    assert db_state.balances(payer, first, second) == [10_000, 0, 500]


# --- Unknown firms --------------------------------------------------------------------------


def test_unknown_last_payee_stores_the_denial_and_records_no_payment(
    create_firms: "CreateFirms", use_case: MakeBulkPayment, db_state: "DbState"
) -> None:
    """The last payment's payee does not exist -> 422 ``unknown_firm`` stored;
    no payment of the request is recorded and no balance changes."""
    payer, first, second = create_firms(10_000, 0, 0)
    key = new_key()
    orders = (pay(first, 100), pay(second, 200), pay(uuid4(), 300, "Nobody"))

    outcome = use_case.execute(MakeBulkPaymentCommand(key, payer.uuid, orders))

    assert outcome == UNKNOWN_FIRM
    assert db_state.requests(payer) == [
        (payer.id, key, "bulk", stored_request(*orders), 422, error_body(UNKNOWN_FIRM))
    ]
    assert db_state.payments(payer, first, second) == []
    assert db_state.balances(payer, first, second) == [10_000, 0, 0]


def test_unknown_payer_is_denied_and_nothing_is_stored(
    create_firms: "CreateFirms", use_case: MakeBulkPayment, db_state: "DbState"
) -> None:
    """An unknown payer -> 422 ``unknown_firm``; no request row,
    payment or balance change (there is no payer to store it for)."""
    (payee,) = create_firms(700)
    before = db_state.table_counts()

    outcome = use_case.execute(MakeBulkPaymentCommand(new_key(), uuid4(), (pay(payee, 100),)))

    assert outcome == UNKNOWN_FIRM
    assert db_state.table_counts() == before
    assert db_state.balances(payee) == [700]


# --- Atomicity ------------------------------------------------------------------------------


class InjectedFailure(Exception):
    """A failure injected by the test."""


class FailingPayments:
    """The real payment repository; raises ``InjectedFailure`` right after a real ``add``."""

    def __init__(self, real: SqlPaymentRepository, written: list[CreatedPayment]) -> None:
        self._real = real
        self._written = written

    def add(self, plan: TransferPlan) -> tuple[CreatedPayment, ...]:
        self._written.extend(self._real.add(plan))
        raise InjectedFailure("after the payments were written")


class FailingAfterPaymentsUnitOfWork:
    """A real ``SqlUnitOfWork`` whose payment repository fails after writing; everything else
    (transaction, rollback, every SQL statement) is the production one."""

    def __init__(self, engine: Engine, written: list[CreatedPayment]) -> None:
        self._inner = SqlUnitOfWork(engine)
        self._written = written

    @property
    def firms(self) -> SqlFirmRepository:
        return self._inner.firms

    @property
    def payments(self) -> FailingPayments:
        return FailingPayments(self._inner.payments, self._written)

    @property
    def requests(self) -> SqlPaymentRequestRepository:
        return self._inner.requests

    def __enter__(self) -> Self:
        self._inner.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._inner.__exit__(exc_type, exc, traceback)

    def commit(self) -> None:
        self._inner.commit()


def test_a_failure_after_the_first_writes_rolls_everything_back(
    create_firms: "CreateFirms", service_engine: "ServiceEngine", db_state: "DbState"
) -> None:
    """Balances and payments were written in the transaction when the
    failure hits; afterwards no payment, no request row and no balance change exist."""
    # Given a service whose payment repository fails right after writing
    payer, first, second = create_firms(10_000, 0, 0)
    written: list[CreatedPayment] = []
    engine = service_engine(2)
    failing = MakeBulkPayment(lambda: FailingAfterPaymentsUnitOfWork(engine, written))
    before = db_state.table_counts()
    command = MakeBulkPaymentCommand(new_key(), payer.uuid, (pay(first, 1_000), pay(second, 2_000)))

    # When a valid request is executed, Then the failure propagates
    with pytest.raises(InjectedFailure):
        failing.execute(command)

    # And the payments had really been written inside the transaction
    assert [(p.payee_uuid, p.amount) for p in written] == [
        (first.uuid, Money(1_000)),
        (second.uuid, Money(2_000)),
    ]
    # And nothing of it was committed
    assert db_state.table_counts() == before
    assert db_state.payments(payer, first, second) == []
    assert db_state.requests(payer) == []
    assert db_state.balances(payer, first, second) == [10_000, 0, 0]


# --- Repeat with the same content -----------------------------------------------------------


def test_repeat_with_the_same_content_written_differently_replays_the_stored_201(
    create_firms: "CreateFirms", use_case: MakeBulkPayment, db_state: "DbState"
) -> None:
    """The same key and the same payments written differently ("300" vs "300.00",
    "12.5" vs "12.50", other JSON key order) -> the stored 201 outcome; money moved once."""
    # Given a payer that got 201 for a request
    payer, first, second = create_firms(100_000, 0, 0)
    key = new_key()
    original = json.dumps(
        {
            "payer_firm_uuid": str(payer.uuid),
            "payments": [
                {"amount": "300", "payee_firm_uuid": str(first.uuid), "description": "Fees"},
                {"amount": "12.5", "payee_firm_uuid": str(second.uuid), "description": "Tax"},
            ],
        }
    ).encode()
    rewritten = json.dumps(
        {
            "payments": [
                {"description": "Fees", "payee_firm_uuid": str(first.uuid), "amount": "300.00"},
                {"description": "Tax", "amount": "12.50", "payee_firm_uuid": str(second.uuid)},
            ],
            "payer_firm_uuid": str(payer.uuid),
        }
    ).encode()
    first_outcome = use_case.execute(parse_command(original, JSON, key))
    assert isinstance(first_outcome, BulkPaymentResult)

    # When the same request, written differently, is sent with the same key
    repeat_outcome = use_case.execute(parse_command(rewritten, JSON, key))

    # Then it gets the stored outcome (same payment ids) and no money moves again
    assert repeat_outcome == first_outcome
    assert [p.amount for p in first_outcome.payments] == [Money(30_000), Money(1_250)]
    assert db_state.balances(payer, first, second) == [68_750, 30_000, 1_250]
    assert len(db_state.payments(payer)) == 2
    assert len(db_state.requests(payer)) == 1


# --- Repeat of a stored denial --------------------------------------------------------------


def test_a_stored_422_is_replayed_after_the_payer_was_topped_up(
    create_firms: "CreateFirms", use_case: MakeBulkPayment, db_state: "DbState"
) -> None:
    """422 for insufficient funds, then the payer is topped up outside the service,
    then the same request with the same key -> the stored 422; no money moves."""
    # Given a request denied for insufficient funds
    payer, payee = create_firms(10_000, 0)
    command = MakeBulkPaymentCommand(new_key(), payer.uuid, (pay(payee, 10_001),))
    assert use_case.execute(command) == INSUFFICIENT_FUNDS
    # And the payer now has enough money
    db_state.set_balance(payer, 100_000)

    # When the same request is sent again with the same key
    outcome = use_case.execute(command)

    # Then the stored denial is returned and nothing moves
    assert outcome == INSUFFICIENT_FUNDS
    assert db_state.balances(payer, payee) == [100_000, 0]
    assert db_state.payments(payer, payee) == []
    assert [row[4] for row in db_state.requests(payer)] == [422]


# --- Same key, different content ------------------------------------------------------------

OrdersOf = Callable[[Firm, Firm], tuple[PaymentOrder, ...]]


def original_orders(a: Firm, b: Firm) -> tuple[PaymentOrder, ...]:
    """The first request of the conflict tests: two payments to two payees."""
    return (pay(a, 1_000, "First"), pay(b, 2_000, "Second"))


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param(lambda a, b: (pay(a, 1_001, "First"), pay(b, 2_000, "Second")), id="amount"),
        pytest.param(lambda _a, b: (pay(b, 1_000, "First"), pay(b, 2_000, "Second")), id="payee"),
        pytest.param(
            lambda a, b: (pay(a, 1_000, "First!"), pay(b, 2_000, "Second")), id="description"
        ),
        pytest.param(lambda a, _b: (pay(a, 1_000, "First"),), id="one payment fewer"),
        pytest.param(lambda a, b: (pay(b, 2_000, "Second"), pay(a, 1_000, "First")), id="order"),
    ],
)
def test_same_key_with_different_content_is_a_conflict_and_changes_nothing(
    changed: OrdersOf,
    create_firms: "CreateFirms",
    use_case: MakeBulkPayment,
    db_state: "DbState",
) -> None:
    """A payer reuses its key for a request with another amount, payee,
    description, one payment fewer or swapped order -> ``IdempotencyConflict``; nothing changes."""
    # Given a payer that got 201 under a key
    payer, a, b = create_firms(10_000, 0, 0)
    key = new_key()
    first = use_case.execute(MakeBulkPaymentCommand(key, payer.uuid, original_orders(a, b)))
    assert isinstance(first, BulkPaymentResult)
    before = (
        db_state.balances(payer, a, b),
        db_state.payments(payer),
        db_state.requests(payer),
        db_state.table_counts(),
    )

    # When it sends different content with the same key, Then it is a conflict
    with pytest.raises(IdempotencyConflict):
        use_case.execute(MakeBulkPaymentCommand(key, payer.uuid, changed(a, b)))

    # And nothing changed
    assert before == (
        db_state.balances(payer, a, b),
        db_state.payments(payer),
        db_state.requests(payer),
        db_state.table_counts(),
    )
    assert before[0] == [7_000, 1_000, 2_000]


# --- Same key, another payer ----------------------------------------------------------------


def test_the_same_key_used_by_another_payer_is_processed_as_a_new_request(
    create_firms: "CreateFirms", use_case: MakeBulkPayment, db_state: "DbState"
) -> None:
    """Payer A uses a key, then payer B uses the same key -> B's request is
    processed as new: B pays, and each payer has its own stored request."""
    # Given payer A that got 201 under a key
    payer_a, payer_b, payee = create_firms(10_000, 20_000, 0)
    key = new_key()
    orders = (pay(payee, 1_000, "Same content"),)
    outcome_a = use_case.execute(MakeBulkPaymentCommand(key, payer_a.uuid, orders))
    assert isinstance(outcome_a, BulkPaymentResult)

    # When payer B sends a request with the same key
    outcome_b = use_case.execute(MakeBulkPaymentCommand(key, payer_b.uuid, orders))

    # Then B's request is processed on its own
    assert isinstance(outcome_b, BulkPaymentResult)
    assert outcome_b.payer_uuid == payer_b.uuid
    assert outcome_b.total == Money(1_000)
    assert [p.id for p in outcome_b.payments] != [p.id for p in outcome_a.payments]
    assert db_state.balances(payer_a, payer_b, payee) == [9_000, 19_000, 2_000]
    assert [(row[0], row[1], row[4]) for row in db_state.requests(payer_a, payer_b)] == [
        (payer_a.id, key, 201),
        (payer_b.id, key, 201),
    ]
    assert db_state.links(payer_b, key) == [p.id for p in outcome_b.payments]
