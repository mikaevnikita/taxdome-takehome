"""A bulk payment that fails half way leaves nothing behind (AC-9).

Failures are injected inside ``SqlUnitOfWork`` after real writes have happened: an exception
raised by a wrapper around the real repositories, after the transfer was written (bulk payment,
payments, ledger entries, balances) or after the outcome was saved, through the use case exactly
as the service runs it. A real database error inside the transaction is covered by
``tests/api/test_internal_errors.py``.

Afterwards no payment, ledger entry, bulk payment or balance change exists, and the idempotency
key is not consumed: the same key can be used again and is processed normally (ADR 0003).
"""

from collections.abc import Callable
from types import TracebackType
from typing import TYPE_CHECKING, Self
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text

from firm_payments.application.dto import (
    BulkPaymentResult,
    Denial,
    MakeBulkPaymentCommand,
    Outcome,
    StoredOutcome,
)
from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder, TransferPlan
from firm_payments.infrastructure.repositories import (
    SqlFirmRepository,
    SqlIdempotencyRepository,
    SqlTransferRepository,
)
from firm_payments.infrastructure.unit_of_work import SqlUnitOfWork

if TYPE_CHECKING:
    from tests.conftest import DbState

pytestmark = pytest.mark.integration

CreateFirms = Callable[..., tuple[Firm, ...]]


class InjectedFailure(Exception):
    """A failure injected by the test (not a subclass of anything production code raises)."""


# --- failure injection around the real repositories ----------------------------------------


class FailingTransfers:
    """The real transfer repository; raises ``InjectedFailure`` right after a successful add."""

    def __init__(self, real: SqlTransferRepository, written: list[object]) -> None:
        self._real = real
        self._written = written

    def add(self, plan: TransferPlan, idempotency_key: str) -> BulkPaymentResult:
        result = self._real.add(plan, idempotency_key)
        self._written.append(result)
        raise InjectedFailure("after the transfer was written")


class FailingIdempotency:
    """The real idempotency repository; raises ``InjectedFailure`` right after saving."""

    def __init__(self, real: SqlIdempotencyRepository, saved: list[object]) -> None:
        self._real = real
        self._saved = saved

    def claim(self, key: str, request_hash: str) -> bool:
        return self._real.claim(key, request_hash)

    def get(self, key: str) -> StoredOutcome:
        return self._real.get(key)

    def save_outcome(self, key: str, outcome: Outcome) -> None:
        self._real.save_outcome(key, outcome)
        self._saved.append(outcome)
        raise InjectedFailure("after the outcome was saved")


class FailingUnitOfWork:
    """A real ``SqlUnitOfWork`` whose transfer or idempotency port fails after writing.

    ``fail_after`` is ``"add"`` or ``"save_outcome"``; everything else is delegated unchanged,
    so the transaction, its rollback and every SQL statement are the production ones.
    """

    def __init__(self, engine: Engine, fail_after: str, recorded: list[object]) -> None:
        self._inner = SqlUnitOfWork(engine)
        self._fail_after = fail_after
        self._recorded = recorded

    @property
    def firms(self) -> SqlFirmRepository:
        return self._inner.firms

    @property
    def transfers(self) -> SqlTransferRepository | FailingTransfers:
        if self._fail_after == "add":
            return FailingTransfers(self._inner.transfers, self._recorded)
        return self._inner.transfers

    @property
    def idempotency(self) -> SqlIdempotencyRepository | FailingIdempotency:
        if self._fail_after == "save_outcome":
            return FailingIdempotency(self._inner.idempotency, self._recorded)
        return self._inner.idempotency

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


# --- helpers -------------------------------------------------------------------------------


def new_key() -> str:
    """A fresh idempotency key in the allowed alphabet."""
    return f"t2-inv3-{uuid4().hex}"


def payments_with_ids(engine: Engine, ids: list[int]) -> int:
    """Number of stored payments among ``ids``."""
    with engine.connect() as conn:
        return int(
            conn.execute(
                text("SELECT count(*) FROM payments WHERE id = ANY(:ids)"), {"ids": ids}
            ).scalar_one()
        )


# --- failures injected through the use case ------------------------------------------------


@pytest.mark.timeout(30)
def test_failure_after_payments_and_ledger_were_inserted_rolls_back_everything(
    app_engine: Engine,
    owner_engine: Engine,
    create_firms: CreateFirms,
    db_state: "DbState",
    use_case: MakeBulkPayment,
) -> None:
    """AC-9: an error after the transfer rows were written leaves nothing."""
    # Given an affordable multi-payment request and a transfer port that fails after writing
    payer, first, second = create_firms(10_000, 0, 0)
    key = new_key()
    command = MakeBulkPaymentCommand(
        key,
        payer.uuid,
        (
            PaymentOrder(first.uuid, Money(4_000), "First"),
            PaymentOrder(second.uuid, Money(3_000), "Second"),
            PaymentOrder(first.uuid, Money(2_000), "Last"),
        ),
    )
    written: list[object] = []
    failing = MakeBulkPayment(lambda: FailingUnitOfWork(app_engine, "add", written))

    # When the use case runs, Then the injected error propagates
    with pytest.raises(InjectedFailure, match="after the transfer was written"):
        failing.execute(command)

    # And the rows really had been inserted inside the transaction (three payment ids)
    [partial] = written
    assert isinstance(partial, BulkPaymentResult)
    payment_ids = [payment.id for payment in partial.payments]
    assert len(payment_ids) == 3

    # But none of them, no ledger entry and no balance change survived
    assert payments_with_ids(owner_engine, payment_ids) == 0
    assert db_state.rows_written_for(payer, first, second) == (0, 0, 0)
    assert db_state.balances(payer, first, second) == [10_000, 0, 0]

    # And the key was not consumed: the same key is processed normally afterwards
    assert db_state.stored_key(key) == []
    retried = use_case.execute(command)
    assert isinstance(retried, BulkPaymentResult)
    assert db_state.balances(payer, first, second) == [1_000, 6_000, 3_000]
    assert db_state.rows_written_for(payer, first, second) == (1, 3, 4)
    assert db_state.unreconciled_firms(payer, first, second) == []


@pytest.mark.timeout(30)
def test_failure_after_the_accepted_outcome_was_saved_rolls_back_everything(
    app_engine: Engine, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """An error on the very last step before commit leaves no rows and a free key."""
    payer, payee = create_firms(10_000, 0)
    key = new_key()
    command = MakeBulkPaymentCommand(
        key, payer.uuid, (PaymentOrder(payee.uuid, Money(10_000), "Everything"),)
    )
    saved: list[object] = []
    failing = MakeBulkPayment(lambda: FailingUnitOfWork(app_engine, "save_outcome", saved))

    with pytest.raises(InjectedFailure, match="after the outcome was saved"):
        failing.execute(command)

    [outcome] = saved
    assert isinstance(outcome, BulkPaymentResult)
    assert db_state.rows_written_for(payer, payee) == (0, 0, 0)
    assert db_state.balances(payer, payee) == [10_000, 0]
    assert db_state.stored_key(key) == []


@pytest.mark.timeout(30)
def test_failure_after_a_denial_was_saved_leaves_the_key_free(
    app_engine: Engine, create_firms: CreateFirms, db_state: "DbState", use_case: MakeBulkPayment
) -> None:
    """AC-9 / ADR 0003: a denial that is not committed does not consume the key."""
    # Given a request the payer cannot afford and a port that fails after saving the denial
    payer, first, second = create_firms(10_000, 0, 0)
    key = new_key()
    command = MakeBulkPaymentCommand(
        key,
        payer.uuid,
        (
            PaymentOrder(first.uuid, Money(5_000), "Half"),
            PaymentOrder(second.uuid, Money(5_001), "Half and a cent"),
        ),
    )
    saved: list[object] = []
    failing = MakeBulkPayment(lambda: FailingUnitOfWork(app_engine, "save_outcome", saved))

    # When it runs, Then the denial was saved inside the transaction and the error propagates
    with pytest.raises(InjectedFailure):
        failing.execute(command)
    assert saved == [
        Denial(
            "insufficient_funds",
            "The paying firm does not have enough funds for all payments in the request.",
        )
    ]

    # And nothing persisted, not even the key
    assert db_state.stored_key(key) == []
    assert db_state.rows_written_for(payer, first, second) == (0, 0, 0)
    assert db_state.balances(payer, first, second) == [10_000, 0, 0]

    # And the same key is then processed normally (denied again, now committed)
    again = use_case.execute(command)
    assert again == saved[0]
    assert len(db_state.stored_key(key)) == 1
    assert db_state.rows_written_for(payer, first, second) == (0, 0, 0)
