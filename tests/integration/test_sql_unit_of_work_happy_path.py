"""``SqlUnitOfWork`` and the SQL repositories write an accepted bulk payment (real database).

Covers, as the service account ``app``:
- the idempotency key claim (``True`` once) and the stored outcome read back as an equal value;
- ``lock_by_uuids``: existing firms only, in id order, really locked ``FOR UPDATE``;
- ``set_balances`` + ``TransferRepository.add``: one ``bulk_payments`` row, payments in request
  order, a debit of ``-total`` and one credit per payment summing to zero, and
  ``balance = opening + sum(entries)`` for every firm involved;
- everything in one transaction: without ``commit`` (or on an exception) nothing persists.

Firms are committed by the owner with random uuids (``create_firms``); keys are random.
Committed state is read as the owner through ``db_state`` (``tests/conftest.py``).
"""

from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import psycopg
import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from firm_payments.application.dto import (
    BulkPaymentResult,
    CreatedPayment,
    MakeBulkPaymentCommand,
    StoredOutcome,
)
from firm_payments.application.make_bulk_payment import request_hash
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder, plan_transfer
from firm_payments.infrastructure.unit_of_work import SqlUnitOfWork

if TYPE_CHECKING:
    from tests.conftest import DbState

pytestmark = pytest.mark.integration

LOCK_NOT_AVAILABLE = "55P03"
CreateFirms = Callable[..., tuple[Firm, ...]]


class InjectedFailure(Exception):
    """A failure injected by the test (not a subclass of anything production code raises)."""


# --- helpers -------------------------------------------------------------------------------


def new_key() -> str:
    """A fresh idempotency key in the allowed alphabet."""
    return f"t1-{uuid4().hex}"


def bulk_rows(engine: Engine, key: str) -> list[tuple[int, UUID, int, int]]:
    """``(id, uuid, payer_firm_id, total_cents)`` of the bulk payment stored under ``key``."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, uuid, payer_firm_id, total_cents FROM bulk_payments "
                "WHERE idempotency_key = :k"
            ),
            {"k": key},
        ).tuples()
        return [(int(i), u, int(p), int(t)) for i, u, p, t in rows]


def payment_rows(engine: Engine, bulk_id: int) -> list[tuple[int, int, int, int, str]]:
    """``(id, payer, payee, amount_cents, description)`` of a bulk payment, by id."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, payer_firm_id, payee_firm_id, amount_cents, description "
                "FROM payments WHERE bulk_payment_id = :b ORDER BY id"
            ),
            {"b": bulk_id},
        ).tuples()
        return [(int(i), int(a), int(b), int(c), str(d)) for i, a, b, c, d in rows]


def ledger_rows(engine: Engine, bulk_id: int) -> list[tuple[int, int | None, int]]:
    """``(firm_id, payment_id, amount_cents)`` of a bulk payment's entries, by id."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT firm_id, payment_id, amount_cents FROM ledger_entries "
                "WHERE bulk_payment_id = :b ORDER BY id"
            ),
            {"b": bulk_id},
        ).tuples()
        return [(int(f), None if p is None else int(p), int(a)) for f, p, a in rows]


def try_lock_now(engine: Engine, firm: Firm) -> str | None:
    """Try ``FOR UPDATE NOWAIT`` on ``firm`` from another connection; SQLSTATE on failure."""
    with engine.connect() as conn:
        try:
            with conn.begin():
                conn.execute(
                    text("SELECT id FROM firms WHERE id = :id FOR UPDATE NOWAIT"), {"id": firm.id}
                )
        except DBAPIError as error:
            driver_error = error.orig
        else:
            return None
    assert isinstance(driver_error, psycopg.Error)
    return driver_error.sqlstate


def write_transfer(
    uow: SqlUnitOfWork, key: str, payer: Firm, orders: tuple[PaymentOrder, ...]
) -> BulkPaymentResult:
    """Run the accepted-payment steps of the use case inside an open ``uow`` (no commit)."""
    command = MakeBulkPaymentCommand(key, payer.uuid, orders)
    assert uow.idempotency.claim(key, request_hash(command)) is True
    firms = uow.firms.lock_by_uuids(
        frozenset({payer.uuid} | {order.payee_uuid for order in orders})
    )
    plan = plan_transfer(payer.uuid, orders, firms)
    uow.firms.set_balances(plan.new_balances)
    result = uow.transfers.add(plan, key)
    uow.idempotency.save_outcome(key, result)
    return result


# --- idempotency repository ----------------------------------------------------------------


@pytest.mark.timeout(30)
def test_claim_returns_true_for_a_new_key_and_false_once_it_is_taken(
    migrated_database: None, app_engine: Engine, db_state: "DbState"
) -> None:
    """A key is owned by exactly one transaction; a later claim gets False."""
    key = new_key()

    # Given a committed claim of a new key
    with SqlUnitOfWork(app_engine) as uow:
        assert uow.idempotency.claim(key, "first-hash") is True
        uow.commit()

    # When another transaction claims the same key
    with SqlUnitOfWork(app_engine) as uow:
        claimed_again = uow.idempotency.claim(key, "second-hash")

    # Then it does not own it and the first hash stays stored
    assert claimed_again is False
    assert db_state.stored_key(key) == [("first-hash", None)]


# --- firm repository -----------------------------------------------------------------------


@pytest.mark.timeout(30)
def test_lock_by_uuids_returns_existing_firms_in_id_order_and_skips_unknown_ones(
    app_engine: Engine, create_firms: CreateFirms
) -> None:
    """One statement resolves the uuids; unknown uuids are simply absent."""
    # Given three committed firms and one uuid that matches no firm
    first, second, third = create_firms(100, 0, 7_500)
    unknown = uuid4()

    # When they are locked in an arbitrary set order
    with SqlUnitOfWork(app_engine) as uow:
        locked = uow.firms.lock_by_uuids(frozenset({third.uuid, unknown, first.uuid, second.uuid}))

    # Then exactly the existing firms come back with their current state, by ascending id
    assert dict(locked) == {first.uuid: first, second.uuid: second, third.uuid: third}
    assert [firm.id for firm in locked.values()] == [first.id, second.id, third.id]


@pytest.mark.timeout(30)
def test_lock_by_uuids_holds_row_locks_until_the_transaction_ends(
    app_engine: Engine, create_firms: CreateFirms
) -> None:
    """The rows are locked FOR UPDATE inside the unit of work."""
    locked_firm, other_firm = create_firms(100, 100)

    # Given a unit of work that locked one firm
    with SqlUnitOfWork(app_engine) as uow:
        uow.firms.lock_by_uuids(frozenset({locked_firm.uuid}))

        # Then another transaction cannot lock that row, but can lock an unrelated one
        assert try_lock_now(app_engine, locked_firm) == LOCK_NOT_AVAILABLE
        assert try_lock_now(app_engine, other_firm) is None

    # And after the unit of work ends the row is free again
    assert try_lock_now(app_engine, locked_firm) is None


# --- transfer repository: one balanced ledger transaction ----------------------------------


@pytest.mark.timeout(30)
def test_accepted_transfer_writes_payments_ledger_and_balances_in_one_transaction(
    app_engine: Engine, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-1: the complete set of rows for one payment."""
    # Given a payer and two payees, the first of which gets two payments
    payer, nair, lopez = create_firms(5_000_000, 200_000, 50_000)
    orders = (
        PaymentOrder(nair.uuid, Money(625_000), "Overflow returns, August 2026"),
        PaymentOrder(nair.uuid, Money(580_050), "Amended returns, August 2026"),
        PaymentOrder(lopez.uuid, Money(120_075), "Bookkeeping cleanup, 3 clients"),
    )
    key = new_key()

    # When the transfer is written and committed
    with SqlUnitOfWork(app_engine) as uow:
        result = write_transfer(uow, key, payer, orders)
        uow.commit()

    # Then balances are debited and credited (Nair with the sum of its two payments)
    assert db_state.balances(payer, nair, lopez) == [3_674_875, 1_405_050, 170_075]

    # And there is exactly one bulk payment for the key, with the server-computed total
    [(bulk_id, bulk_uuid, bulk_payer, total)] = bulk_rows(app_engine, key)
    assert (bulk_uuid, bulk_payer, total) == (result.bulk_payment_id, payer.id, 1_325_125)

    # And the payments are stored in request order
    payments = payment_rows(app_engine, bulk_id)
    assert [row[1:] for row in payments] == [
        (payer.id, nair.id, 625_000, "Overflow returns, August 2026"),
        (payer.id, nair.id, 580_050, "Amended returns, August 2026"),
        (payer.id, lopez.id, 120_075, "Bookkeeping cleanup, 3 clients"),
    ]
    payment_ids = [row[0] for row in payments]

    # And the ledger holds one debit of -total and one credit per payment, summing to zero
    entries = ledger_rows(app_engine, bulk_id)
    assert sorted(entries, key=lambda e: (e[1] is not None, e[1] or 0)) == [
        (payer.id, None, -1_325_125),
        (nair.id, payment_ids[0], 625_000),
        (nair.id, payment_ids[1], 580_050),
        (lopez.id, payment_ids[2], 120_075),
    ]
    assert sum(amount for _, _, amount in entries) == 0

    # And every involved firm reconciles: balance = opening + sum(entries)
    assert db_state.unreconciled_firms(payer, nair, lopez) == []

    # And the returned result describes exactly the stored rows
    assert result == BulkPaymentResult(
        bulk_payment_id=bulk_uuid,
        payer_uuid=payer.uuid,
        total=Money(1_325_125),
        payments=(
            CreatedPayment(payment_ids[0], nair.uuid, Money(625_000), orders[0].description),
            CreatedPayment(payment_ids[1], nair.uuid, Money(580_050), orders[1].description),
            CreatedPayment(payment_ids[2], lopez.uuid, Money(120_075), orders[2].description),
        ),
        created_at=result.created_at,
    )
    assert result.created_at.utcoffset() == timedelta(0)


@pytest.mark.timeout(30)
def test_result_created_at_is_the_stored_creation_time_of_the_bulk_payment(
    app_engine: Engine, create_firms: CreateFirms
) -> None:
    """The ledger transaction has a creation time; the result reports that very time."""
    payer, payee = create_firms(1_000, 0)
    key = new_key()

    with SqlUnitOfWork(app_engine) as uow:
        result = write_transfer(uow, key, payer, (PaymentOrder(payee.uuid, Money(1), "x"),))
        uow.commit()

    with app_engine.connect() as conn:
        stored_at = conn.execute(
            text("SELECT created_at FROM bulk_payments WHERE idempotency_key = :k"), {"k": key}
        ).scalar_one()
    assert result.created_at == stored_at


@pytest.mark.timeout(30)
def test_saved_outcome_is_read_back_as_an_equal_result_with_its_request_hash(
    app_engine: Engine, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """ADR 0003: the 201 outcome is stored under the key and reads back unchanged."""
    payer, payee = create_firms(10_000, 0)
    orders = (
        PaymentOrder(payee.uuid, Money(9_999), "Almost all"),
        PaymentOrder(payee.uuid, Money(1), "Ünïcode description ✓"),
    )
    key = new_key()

    with SqlUnitOfWork(app_engine) as uow:
        result = write_transfer(uow, key, payer, orders)
        uow.commit()

    with SqlUnitOfWork(app_engine) as uow:
        stored = uow.idempotency.get(key)

    expected_hash = request_hash(MakeBulkPaymentCommand(key, payer.uuid, orders))
    assert stored == StoredOutcome(request_hash=expected_hash, outcome=result)
    [(stored_hash, stored_json)] = db_state.stored_key(key)
    assert stored_hash == expected_hash
    assert stored_json is not None


# --- one transaction: all or nothing -------------------------------------------------------


@pytest.mark.timeout(30)
def test_leaving_the_unit_of_work_without_commit_persists_nothing(
    app_engine: Engine, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """Every row of the operation is in the one rolled-back transaction."""
    payer, payee = create_firms(10_000, 0)
    key = new_key()

    # Given a complete transfer written inside a unit of work
    with SqlUnitOfWork(app_engine) as uow:
        write_transfer(uow, key, payer, (PaymentOrder(payee.uuid, Money(10_000), "All"),))
        # When the block ends without commit

    # Then no balance, key, bulk payment, payment or ledger entry persisted
    assert db_state.balances(payer, payee) == [10_000, 0]
    assert db_state.stored_key(key) == []
    assert db_state.rows_written_for(payer, payee) == (0, 0, 0)


@pytest.mark.timeout(30)
def test_an_exception_inside_the_unit_of_work_rolls_back_and_propagates(
    app_engine: Engine, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """An error after all writes leaves no partial writes and is never suppressed."""
    payer, payee = create_firms(10_000, 0)
    key = new_key()

    def write_then_fail() -> None:
        with SqlUnitOfWork(app_engine) as uow:
            write_transfer(uow, key, payer, (PaymentOrder(payee.uuid, Money(500), "Half"),))
            raise InjectedFailure("boom")

    # When the block raises after all writes, Then the error propagates unchanged
    with pytest.raises(InjectedFailure, match="boom"):
        write_then_fail()

    # And nothing persisted

    assert db_state.balances(payer, payee) == [10_000, 0]
    assert db_state.stored_key(key) == []
    assert db_state.rows_written_for(payer, payee) == (0, 0, 0)
