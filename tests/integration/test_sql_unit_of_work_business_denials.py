"""Business denials on the real database (AC-7, AC-8, AC-9, AC-13).

The use case wired to ``SqlUnitOfWork`` as the service account ``app``:
- an unknown payer or payee, a self-payment and a payee pushed over ``MAX_BALANCE_CENTS`` are
  denied with their ``Denial``; the transaction commits only the idempotency key with the request
  hash and the denial outcome (``code`` and ``message``); no bulk payment, payment, ledger entry
  or balance change;
- a payee may reach exactly ``MAX_BALANCE_CENTS`` (accepted, reconciles) - the database ``CHECK``
  allows that balance;
- concurrent payers crediting one payee near the limit are decided on the locked balance: the
  credits that fit are accepted, the rest are denied, the payee never exceeds the limit and money
  is conserved.
"""

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text

from firm_payments.application.dto import (
    BulkPaymentResult,
    Denial,
    MakeBulkPaymentCommand,
    Outcome,
)
from firm_payments.application.make_bulk_payment import MakeBulkPayment, request_hash
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import MAX_BALANCE_CENTS, Money
from firm_payments.domain.transfer import PaymentOrder

if TYPE_CHECKING:
    from tests.conftest import DbState

pytestmark = pytest.mark.integration

UNKNOWN_FIRM = Denial("unknown_firm", "The paying firm or a receiving firm does not exist.")
SELF_PAYMENT = Denial("self_payment", "A firm cannot pay itself.")
BALANCE_LIMIT = Denial(
    "balance_limit_exceeded", "A receiving firm's balance would exceed the allowed limit."
)
NEAR_LIMIT_CENTS = MAX_BALANCE_CENTS - 500
"""A payee $5.00 below the balance limit."""
CreateFirms = Callable[..., tuple[Firm, ...]]


# --- helpers -------------------------------------------------------------------------------


def new_key() -> str:
    """A fresh idempotency key in the allowed alphabet."""
    return f"t4-{uuid4().hex}"


def firm_count_with_uuid(engine: Engine, firm_uuid: UUID) -> int:
    """Number of firms with ``firm_uuid`` (0 for an unknown firm)."""
    with engine.connect() as conn:
        return int(
            conn.execute(
                text("SELECT count(*) FROM firms WHERE uuid = :u"), {"u": firm_uuid}
            ).scalar_one()
        )


def pay(payee_uuid: UUID, cents: int, description: str = "Payment") -> PaymentOrder:
    """One payment order of ``cents`` to ``payee_uuid``."""
    return PaymentOrder(payee_uuid, Money(cents), description)


def assert_denied_and_nothing_written(
    db_state: "DbState",
    command: MakeBulkPaymentCommand,
    outcome: Outcome,
    expected: Denial,
    firms: tuple[Firm, ...],
) -> None:
    """The outcome is ``expected``; balances unchanged; no rows; only the key with the denial."""
    assert outcome == expected
    assert db_state.balances(*firms) == [firm.balance.cents for firm in firms]
    assert db_state.rows_written_for(*firms) == (0, 0, 0)
    assert db_state.bulk_payment_count(command.idempotency_key) == 0
    [(stored_hash, stored_outcome)] = db_state.stored_key(command.idempotency_key)
    assert stored_hash == request_hash(command)
    assert stored_outcome["code"] == expected.code
    assert stored_outcome["message"] == expected.message
    assert db_state.unreconciled_firms(*firms) == []


# --- AC-7 / AC-9: unknown firms ------------------------------------------------------------


@pytest.mark.timeout(30)
def test_unknown_payer_is_denied_and_only_the_key_is_stored(
    use_case: MakeBulkPayment, owner_engine: Engine, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-7: a payer uuid that does not exist -> ``unknown_firm``; payee untouched."""
    # Given an existing payee and a payer uuid that is not in the database
    (payee,) = create_firms(250)
    missing_payer = uuid4()
    command = MakeBulkPaymentCommand(new_key(), missing_payer, (pay(payee.uuid, 100),))

    # When the use case executes it on the real database
    outcome = use_case.execute(command)

    # Then it is denied; nothing but the key with the denial is committed
    assert_denied_and_nothing_written(db_state, command, outcome, UNKNOWN_FIRM, (payee,))
    # And no firm was created for the unknown uuid
    assert firm_count_with_uuid(owner_engine, missing_payer) == 0


@pytest.mark.timeout(30)
def test_unknown_payee_is_denied_and_only_the_key_is_stored(
    use_case: MakeBulkPayment, owner_engine: Engine, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-7: a payee uuid that does not exist -> ``unknown_firm``; payer untouched."""
    (payer,) = create_firms(10_000)
    missing_payee = uuid4()
    command = MakeBulkPaymentCommand(new_key(), payer.uuid, (pay(missing_payee, 100),))

    outcome = use_case.execute(command)

    assert_denied_and_nothing_written(db_state, command, outcome, UNKNOWN_FIRM, (payer,))
    assert firm_count_with_uuid(owner_engine, missing_payee) == 0


@pytest.mark.timeout(30)
def test_request_whose_last_payee_does_not_exist_records_nothing(
    use_case: MakeBulkPayment, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-9 / AC-7: two valid payments then one to an unknown payee -> nothing is recorded."""
    # Given a payer that could afford every payment and two existing payees
    payer, first, second = create_firms(10_000, 0, 250)
    command = MakeBulkPaymentCommand(
        new_key(),
        payer.uuid,
        (
            pay(first.uuid, 1_000, "Valid one"),
            pay(second.uuid, 2_000, "Valid two"),
            pay(uuid4(), 100, "Nobody"),
        ),
    )

    # When the use case executes it
    outcome = use_case.execute(command)

    # Then no payment from the request is recorded and no balance changes
    assert_denied_and_nothing_written(
        db_state, command, outcome, UNKNOWN_FIRM, (payer, first, second)
    )


# --- AC-8: self-payment --------------------------------------------------------------------


@pytest.mark.timeout(30)
def test_self_payment_is_denied_and_only_the_key_is_stored(
    use_case: MakeBulkPayment, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-8: a payment to the payer itself among valid ones -> ``self_payment``."""
    payer, payee = create_firms(10_000, 0)
    command = MakeBulkPaymentCommand(
        new_key(),
        payer.uuid,
        (pay(payee.uuid, 100, "Valid"), pay(payer.uuid, 100, "To myself")),
    )

    outcome = use_case.execute(command)

    assert_denied_and_nothing_written(db_state, command, outcome, SELF_PAYMENT, (payer, payee))


# --- AC-13: payee balance limit ------------------------------------------------------------


@pytest.mark.timeout(30)
def test_payee_pushed_one_cent_over_the_limit_is_denied_and_only_the_key_is_stored(
    use_case: MakeBulkPayment, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-13: payee at MAX - $5.00 receiving $5.01 -> ``balance_limit_exceeded``."""
    # Given a payee $5.00 below the limit (the database CHECK allows balances up to the limit)
    payer, near_limit = create_firms(10_000, NEAR_LIMIT_CENTS)
    command = MakeBulkPaymentCommand(
        new_key(), payer.uuid, (pay(near_limit.uuid, 501, "One cent over"),)
    )

    # When the use case executes it
    outcome = use_case.execute(command)

    # Then it is denied and nothing changes
    assert_denied_and_nothing_written(
        db_state, command, outcome, BALANCE_LIMIT, (payer, near_limit)
    )


@pytest.mark.timeout(30)
def test_payee_may_reach_exactly_the_limit_on_the_database(
    use_case: MakeBulkPayment, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-13 boundary: $3.00 + $2.00 to a payee $5.00 below the limit is accepted."""
    payer, near_limit = create_firms(10_000, NEAR_LIMIT_CENTS)
    key = new_key()
    command = MakeBulkPaymentCommand(
        key, payer.uuid, (pay(near_limit.uuid, 300, "First"), pay(near_limit.uuid, 200, "Second"))
    )

    outcome = use_case.execute(command)

    assert isinstance(outcome, BulkPaymentResult)
    assert outcome.total == Money(500)
    assert db_state.balances(payer, near_limit) == [9_500, MAX_BALANCE_CENTS]
    assert db_state.rows_written_for(payer, near_limit) == (1, 2, 3)
    assert db_state.bulk_payment_count(key) == 1
    assert db_state.unreconciled_firms(payer, near_limit) == []


# --- concurrency: the limit check runs on the locked payee balance -------------------------


@pytest.mark.concurrency
@pytest.mark.timeout(60)
def test_concurrent_credits_never_push_a_payee_over_the_limit(
    use_case: MakeBulkPayment, create_firms: CreateFirms, db_state: "DbState"
) -> None:
    """AC-13: five payers each send $3.00 to a payee $10.00 below the limit at the same time
    -> exactly 3 accepted, 2 denied ``balance_limit_exceeded``."""
    # Given a payee $10.00 below the limit and five payers with $100.00 each
    near_limit, *payers = create_firms(
        MAX_BALANCE_CENTS - 1_000, 10_000, 10_000, 10_000, 10_000, 10_000
    )
    commands = [
        MakeBulkPaymentCommand(new_key(), payer.uuid, (pay(near_limit.uuid, 300, "Three dollars"),))
        for payer in payers
    ]

    # When all five are released together by a barrier, each in its own transaction
    start = threading.Barrier(len(commands), timeout=20)

    def run(command: MakeBulkPaymentCommand) -> Outcome:
        start.wait()
        return use_case.execute(command)

    with ThreadPoolExecutor(max_workers=len(commands)) as pool:
        futures = [pool.submit(run, command) for command in commands]
        outcomes: list[Outcome] = [future.result(timeout=30) for future in futures]

    # Then exactly three are accepted and two are denied by the balance limit
    accepted = [o for o in outcomes if isinstance(o, BulkPaymentResult)]
    denied = [o for o in outcomes if isinstance(o, Denial)]
    assert len(accepted) == 3
    assert denied == [BALANCE_LIMIT, BALANCE_LIMIT]

    # And the payee is $1.00 below the limit; paying payers lost $3.00, denied ones nothing
    expected_payers = [9_700 if isinstance(o, BulkPaymentResult) else 10_000 for o in outcomes]
    assert db_state.balances(near_limit, *payers) == [
        MAX_BALANCE_CENTS - 100,
        *expected_payers,
    ]

    # And only the accepted requests wrote rows; every firm reconciles; money is conserved
    assert db_state.rows_written_for(near_limit, *payers) == (3, 3, 6)
    for command, outcome in zip(commands, outcomes, strict=True):
        expected_bulk = 1 if isinstance(outcome, BulkPaymentResult) else 0
        assert db_state.bulk_payment_count(command.idempotency_key) == expected_bulk
        [(_, stored_outcome)] = db_state.stored_key(command.idempotency_key)
        assert stored_outcome is not None
    assert db_state.unreconciled_firms(near_limit, *payers) == []
    assert sum(db_state.balances(near_limit, *payers)) == MAX_BALANCE_CENTS - 1_000 + 50_000
