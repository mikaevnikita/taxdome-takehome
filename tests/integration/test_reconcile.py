"""Ledger reconciliation on the real database (AC-12).

``reconcile(connection)`` runs the checks of ``firm_payments.infrastructure.reconcile``:

1. ``firm_balance``: every firm's balance equals its opening balance plus its ledger entries;
2a. ``entries_sum_to_zero``: every bulk payment's entries sum to zero;
2b. ``debit_equals_total``: every bulk payment's debit (entries without a payment) is
    ``-total_cents``;
3. ``total_conserved``: the sum of balances equals the sum of opening balances.

Each test starts from an empty schema (``clean_database`` through ``usefixtures``, so it runs
before any firm is created), because the checks cover every row. A consistent history written
by the use case passes as the service account ``app`` (read-only queries); each check then detects a
mismatch crafted as the database owner, reported exactly (check, subject, expected, actual) in
the documented order. ``main`` returns 0, 1 or 2 and prints every mismatch; 2 covers a
missing ``DATABASE_URL`` and an unreachable database (an error, not a mismatch).

Ledger append-only and grants are tested in ``test_ledger_append_only_and_grants.py``.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from sqlalchemy import Engine, make_url, text

from firm_payments.application.dto import BulkPaymentResult, MakeBulkPaymentCommand
from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder
from firm_payments.infrastructure.reconcile import (
    ALL_FIRMS,
    CHECK_DEBIT_EQUALS_TOTAL,
    CHECK_ENTRIES_SUM_TO_ZERO,
    CHECK_FIRM_BALANCE,
    CHECK_TOTAL_CONSERVED,
    Mismatch,
    ReconciliationReport,
    main,
    reconcile,
)

if TYPE_CHECKING:
    from tests.conftest import DbState

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("clean_database")]

CreateFirms = Callable[..., tuple[Firm, ...]]


def new_key() -> str:
    """A fresh idempotency key in the allowed alphabet."""
    return f"t7-{uuid4().hex}"


def pay(payee: Firm, cents: int) -> PaymentOrder:
    """One payment order of ``cents`` to ``payee``."""
    return PaymentOrder(payee.uuid, Money(cents), "Reconciled payment")


def add_to_balance(owner_engine: Engine, firm: Firm, cents: int) -> None:
    """Change ``firm``'s balance by ``cents`` outside the ledger, as the database owner."""
    with owner_engine.begin() as conn:
        conn.execute(
            text("UPDATE firms SET balance_cents = balance_cents + :cents WHERE id = :id"),
            {"cents": cents, "id": firm.id},
        )


def run_reconcile(engine: Engine) -> ReconciliationReport:
    """``reconcile`` on a fresh connection of ``engine``."""
    with engine.connect() as connection:
        return reconcile(connection)


@dataclass(frozen=True)
class History:
    """The firms of ``make_history`` and its first accepted result."""

    payer: Firm
    first: Firm
    second: Firm
    untouched: Firm
    accepted: BulkPaymentResult


def make_history(use_case: MakeBulkPayment, create_firms: CreateFirms) -> History:
    """Four firms and three requests through the use case: two accepted (three payments in
    total), one denied; the fourth firm is never touched. Returns the firms and results."""
    payer, first, second, untouched = create_firms(10_000, 0, 0, 700)
    accepted = use_case.execute(
        MakeBulkPaymentCommand(new_key(), payer.uuid, (pay(first, 2_500), pay(second, 1_000)))
    )
    onward = use_case.execute(MakeBulkPaymentCommand(new_key(), first.uuid, (pay(second, 500),)))
    denied = use_case.execute(
        MakeBulkPaymentCommand(new_key(), second.uuid, (pay(payer, 1_000_000),))
    )
    assert isinstance(accepted, BulkPaymentResult)
    assert isinstance(onward, BulkPaymentResult)
    assert not isinstance(denied, BulkPaymentResult)
    return History(payer, first, second, untouched, accepted)


# --- consistent states pass -----------------------------------------------------------------


@pytest.mark.timeout(60)
def test_consistent_history_passes_every_check_and_reconcile_writes_nothing(
    use_case: MakeBulkPayment,
    create_firms: CreateFirms,
    app_engine: Engine,
    db_state: "DbState",
) -> None:
    """AC-12: after accepted and denied requests every check passes; the report counts all firms
    and bulk payments; running it changes no row."""
    # Given a history of two accepted requests, a denied one and an untouched firm
    make_history(use_case, create_firms)
    before = db_state.table_counts()

    # When reconciliation runs as the service account
    report = run_reconcile(app_engine)

    # Then it is consistent and counts every firm and bulk payment
    assert report == ReconciliationReport(firms_checked=4, bulk_payments_checked=2, mismatches=())
    assert report.ok is True
    # And it wrote nothing
    assert db_state.table_counts() == before


@pytest.mark.timeout(30)
def test_empty_database_is_consistent(app_engine: Engine) -> None:
    """AC-12: no firms and no ledger -> nothing checked, nothing wrong."""
    assert run_reconcile(app_engine) == ReconciliationReport(0, 0, ())


# --- each check detects a crafted mismatch --------------------------------------------------


@pytest.mark.timeout(60)
def test_balance_moved_without_ledger_entries_is_reported_for_both_firms_in_id_order(
    use_case: MakeBulkPayment,
    create_firms: CreateFirms,
    owner_engine: Engine,
    app_engine: Engine,
) -> None:
    """AC-12, check 1: one cent moved from ``first`` to ``second`` outside the ledger -> a
    ``firm_balance`` mismatch per firm (expected = opening + entries, actual = balance), ordered
    by firm id; the total is unchanged, so check 3 passes."""
    # Given a consistent history, then 1 cent moved directly between two balances
    history = make_history(use_case, create_firms)
    first, second = history.first, history.second
    add_to_balance(owner_engine, first, -1)
    add_to_balance(owner_engine, second, 1)

    # When reconciliation runs
    report = run_reconcile(app_engine)

    # Then exactly the two firms are reported, in id order
    assert report == ReconciliationReport(
        firms_checked=4,
        bulk_payments_checked=2,
        mismatches=(
            Mismatch(CHECK_FIRM_BALANCE, str(first.uuid), 2_000, 1_999),
            Mismatch(CHECK_FIRM_BALANCE, str(second.uuid), 1_500, 1_501),
        ),
    )
    assert report.ok is False


@pytest.mark.timeout(60)
def test_balance_raised_without_ledger_entry_breaks_the_firm_and_the_total(
    use_case: MakeBulkPayment,
    create_firms: CreateFirms,
    owner_engine: Engine,
    app_engine: Engine,
) -> None:
    """AC-12, checks 1 and 3: one cent created out of nothing -> ``firm_balance`` for that firm,
    then ``total_conserved`` for ``ALL_FIRMS`` (opening sum 10,700 vs 10,701)."""
    # Given a consistent history, then 1 cent added to the untouched firm's balance
    history = make_history(use_case, create_firms)
    untouched = history.untouched
    add_to_balance(owner_engine, untouched, 1)

    # When reconciliation runs, Then the firm and the total are reported, check 1 first
    assert run_reconcile(app_engine).mismatches == (
        Mismatch(CHECK_FIRM_BALANCE, str(untouched.uuid), 700, 701),
        Mismatch(CHECK_TOTAL_CONSERVED, ALL_FIRMS, 10_700, 10_701),
    )


@pytest.mark.timeout(60)
def test_unbalanced_ledger_entry_is_reported_for_its_firm_and_its_bulk_payment(
    use_case: MakeBulkPayment,
    create_firms: CreateFirms,
    owner_engine: Engine,
    app_engine: Engine,
) -> None:
    """AC-12, checks 1 and 2a: an extra +5 credit entry in an accepted bulk payment ->
    ``firm_balance`` for the payee (expected 1,505, actual 1,500) and ``entries_sum_to_zero`` for
    the bulk payment (expected 0, actual 5); its debit still equals its total (check 2b passes)
    and no balance changed (check 3 passes)."""
    # Given a consistent history, then an extra credit to ``second`` in the first bulk payment
    history = make_history(use_case, create_firms)
    second, accepted = history.second, history.accepted
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO ledger_entries (bulk_payment_id, firm_id, payment_id, amount_cents) "
                "SELECT bp.id, :firm_id, :payment_id, 5 FROM bulk_payments bp WHERE bp.uuid = :uuid"
            ),
            {
                "firm_id": second.id,
                "payment_id": accepted.payments[1].id,
                "uuid": accepted.bulk_payment_id,
            },
        )

    # When reconciliation runs, Then the payee and the bulk payment are reported, check 1 first
    assert run_reconcile(app_engine).mismatches == (
        Mismatch(CHECK_FIRM_BALANCE, str(second.uuid), 1_505, 1_500),
        Mismatch(CHECK_ENTRIES_SUM_TO_ZERO, str(accepted.bulk_payment_id), 0, 5),
    )


@pytest.mark.timeout(60)
def test_debit_that_differs_from_the_bulk_payment_total_is_reported(
    use_case: MakeBulkPayment,
    create_firms: CreateFirms,
    owner_engine: Engine,
    app_engine: Engine,
) -> None:
    """AC-12, check 2b: a stored total one cent above the debit -> only ``debit_equals_total``
    (expected -3,501, actual -3,500)."""
    # Given a consistent history, then the first bulk payment's total raised by 1 cent
    history = make_history(use_case, create_firms)
    accepted = history.accepted
    with owner_engine.begin() as conn:
        conn.execute(
            text("UPDATE bulk_payments SET total_cents = total_cents + 1 WHERE uuid = :uuid"),
            {"uuid": accepted.bulk_payment_id},
        )

    # When reconciliation runs, Then only that bulk payment is reported
    assert run_reconcile(app_engine).mismatches == (
        Mismatch(CHECK_DEBIT_EQUALS_TOTAL, str(accepted.bulk_payment_id), -3_501, -3_500),
    )


# --- the runnable script ----------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_script_exits_0_on_a_consistent_database(
    use_case: MakeBulkPayment,
    create_firms: CreateFirms,
    app_database_url: str,
) -> None:
    """AC-12: ``python -m firm_payments.infrastructure.reconcile`` passes (exit 0)."""
    make_history(use_case, create_firms)

    assert main({"DATABASE_URL": app_database_url}) == 0


@pytest.mark.timeout(60)
def test_script_exits_1_and_prints_every_mismatch(
    use_case: MakeBulkPayment,
    create_firms: CreateFirms,
    owner_engine: Engine,
    app_database_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AC-12: on a mismatch the script exits 1 and its output names each failed check and its
    subject."""
    # Given 1 cent added to the untouched firm outside the ledger
    history = make_history(use_case, create_firms)
    untouched = history.untouched
    add_to_balance(owner_engine, untouched, 1)

    # When the script runs
    exit_code = main({"DATABASE_URL": app_database_url})

    # Then it fails and prints both mismatches
    output = capsys.readouterr()
    printed = output.out + output.err
    assert exit_code == 1
    assert CHECK_FIRM_BALANCE in printed
    assert str(untouched.uuid) in printed
    assert CHECK_TOTAL_CONSERVED in printed
    assert ALL_FIRMS in printed


@pytest.mark.timeout(30)
def test_script_exits_2_and_names_the_variable_when_database_url_is_missing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AC-12 / AC-16: no ``DATABASE_URL`` -> exit 2 and a message naming the variable."""
    exit_code = main({})

    output = capsys.readouterr()
    assert exit_code == 2
    assert "DATABASE_URL" in output.out + output.err


@pytest.mark.timeout(30)
def test_script_exits_2_with_one_line_on_stderr_when_the_database_is_unreachable(
    app_database_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AC-12: ``DATABASE_URL`` set but no database listening -> exit 2, one line on stderr naming
    the problem (no traceback, no URL, no password), nothing on stdout."""
    # Given a URL pointing at a port where no database listens
    url = make_url(app_database_url)
    unreachable = url.set(host="127.0.0.1", port=1)
    unreachable_url = unreachable.render_as_string(hide_password=False)

    # When the script runs
    exit_code = main({"DATABASE_URL": unreachable_url})

    # Then it fails as an error, not as a mismatch, without leaking the connection details
    output = capsys.readouterr()
    assert exit_code == 2
    assert output.out == ""
    lines = output.err.splitlines()
    assert len(lines) == 1, output.err
    assert lines[0].startswith("reconcile: ")
    assert "database" in lines[0].lower()
    assert "Traceback" not in output.err
    assert unreachable_url not in output.err
    if url.password:
        assert url.password not in output.err
