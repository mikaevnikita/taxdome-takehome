"""Ledger reconciliation: proves that balances are a projection of the ledger.

Read-only; run it when no requests are in flight:
``python -m firm_payments.infrastructure.reconcile``. Exit code 0 when consistent, 1 on any
mismatch, 2 on missing configuration or an unreachable database.
"""

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from sqlalchemy import Connection, create_engine, func, select
from sqlalchemy.exc import OperationalError

from firm_payments.infrastructure.config import ConfigError, Settings
from firm_payments.infrastructure.tables import bulk_payments, firms, ledger_entries

CHECK_FIRM_BALANCE: Final = "firm_balance"
CHECK_ENTRIES_SUM_TO_ZERO: Final = "entries_sum_to_zero"
CHECK_DEBIT_EQUALS_TOTAL: Final = "debit_equals_total"
CHECK_TOTAL_CONSERVED: Final = "total_conserved"
ALL_FIRMS: Final = "all firms"


@dataclass(frozen=True, slots=True)
class Mismatch:
    """One failed check; ``subject`` is a firm or bulk payment uuid, or ``ALL_FIRMS``."""

    check: str
    subject: str
    expected: int
    actual: int


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    firms_checked: int
    bulk_payments_checked: int
    mismatches: tuple[Mismatch, ...]

    @property
    def ok(self) -> bool:
        return not self.mismatches


def reconcile(connection: Connection) -> ReconciliationReport:
    """Run all checks; needs only ``SELECT``. Mismatches are ordered by check, then by id."""
    mismatches: list[Mismatch] = []

    # 1. Every firm: balance == opening balance + sum of its entries.
    entries_per_firm = (
        select(
            ledger_entries.c.firm_id,
            func.sum(ledger_entries.c.amount_cents).label("entries_cents"),
        )
        .group_by(ledger_entries.c.firm_id)
        .subquery()
    )
    firm_rows = (
        connection.execute(
            select(
                firms.c.uuid,
                firms.c.opening_balance_cents + func.coalesce(entries_per_firm.c.entries_cents, 0),
                firms.c.balance_cents,
            )
            .outerjoin(entries_per_firm, entries_per_firm.c.firm_id == firms.c.id)
            .order_by(firms.c.id)
        )
        .tuples()
        .all()
    )
    mismatches.extend(
        Mismatch(CHECK_FIRM_BALANCE, str(firm_uuid), int(expected), int(actual))
        for firm_uuid, expected, actual in firm_rows
        if expected != actual
    )

    # 2. Every bulk payment: entries sum to zero; the debit equals -total_cents.
    debit = func.sum(ledger_entries.c.amount_cents).filter(ledger_entries.c.payment_id.is_(None))
    bulk_rows = (
        connection.execute(
            select(
                bulk_payments.c.uuid,
                bulk_payments.c.total_cents,
                func.coalesce(func.sum(ledger_entries.c.amount_cents), 0),
                func.coalesce(debit, 0),
            )
            .outerjoin(ledger_entries, ledger_entries.c.bulk_payment_id == bulk_payments.c.id)
            .group_by(bulk_payments.c.id)
            .order_by(bulk_payments.c.id)
        )
        .tuples()
        .all()
    )
    mismatches.extend(
        Mismatch(CHECK_ENTRIES_SUM_TO_ZERO, str(bulk_uuid), 0, int(entries_sum))
        for bulk_uuid, _total, entries_sum, _debit in bulk_rows
        if entries_sum != 0
    )
    mismatches.extend(
        Mismatch(CHECK_DEBIT_EQUALS_TOTAL, str(bulk_uuid), -total, int(debit_sum))
        for bulk_uuid, total, _entries_sum, debit_sum in bulk_rows
        if debit_sum != -total
    )

    # 3. Money is conserved: sum of balances == sum of opening balances.
    opening_total, balance_total = (
        connection.execute(
            select(
                func.coalesce(func.sum(firms.c.opening_balance_cents), 0),
                func.coalesce(func.sum(firms.c.balance_cents), 0),
            )
        )
        .tuples()
        .one()
    )
    if opening_total != balance_total:
        mismatches.append(
            Mismatch(CHECK_TOTAL_CONSERVED, ALL_FIRMS, int(opening_total), int(balance_total))
        )

    return ReconciliationReport(
        firms_checked=len(firm_rows),
        bulk_payments_checked=len(bulk_rows),
        mismatches=tuple(mismatches),
    )


def main(environ: Mapping[str, str]) -> int:
    """Return the exit code; the driver message is never printed, it names host and port."""
    try:
        settings = Settings.from_env(environ)
    except ConfigError as error:
        sys.stderr.write(f"reconcile: {error}\n")
        return 2
    engine = create_engine(settings.database_url)
    try:
        with engine.connect() as connection:
            report = reconcile(connection)
    except OperationalError:
        sys.stderr.write("reconcile: database is not reachable\n")
        return 2
    finally:
        engine.dispose()
    sys.stdout.write(
        f"reconcile: {report.firms_checked} firms, {report.bulk_payments_checked} bulk payments, "
        f"{len(report.mismatches)} mismatches\n"
    )
    for mismatch in report.mismatches:
        sys.stdout.write(
            f"MISMATCH {mismatch.check} {mismatch.subject}: "
            f"expected {mismatch.expected}, actual {mismatch.actual}\n"
        )
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main(os.environ))
