"""Append-only ledger and least-privilege roles.

- The trigger ``ledger_entries_no_update_delete`` rejects UPDATE and DELETE for every role,
  including the database owner.
- The service account ``app`` owns nothing and has exactly: ``SELECT, UPDATE`` on firms;
  ``SELECT, INSERT, UPDATE`` on idempotency_keys; ``SELECT, INSERT`` on bulk_payments, payments
  and ledger_entries. ``autotest_reader`` has ``SELECT`` only.
- A transaction that fails half-way leaves no partial writes (db-concurrency rule pack).

Rows the ``app`` role must see are committed by the owner with random uuids (no cleanup needed:
the next session starts from a clean schema).
"""

from collections.abc import Callable
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import Connection, Engine, text

pytestmark = pytest.mark.integration

INSUFFICIENT_PRIVILEGE = "42501"
RAISE_EXCEPTION = "P0001"
DESIGNED_TABLES = ("firms", "idempotency_keys", "bulk_payments", "payments", "ledger_entries")
ALL_TABLES = (*DESIGNED_TABLES, "alembic_version")
DbRejects = Callable[..., psycopg.Error]
"""The ``db_rejects`` fixture of ``tests/integration/conftest.py``."""
PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")

APP_GRANTS = {
    ("firms", "SELECT"),
    ("firms", "UPDATE"),
    ("idempotency_keys", "SELECT"),
    ("idempotency_keys", "INSERT"),
    ("idempotency_keys", "UPDATE"),
    ("bulk_payments", "SELECT"),
    ("bulk_payments", "INSERT"),
    ("payments", "SELECT"),
    ("payments", "INSERT"),
    ("ledger_entries", "SELECT"),
    ("ledger_entries", "INSERT"),
}
READER_GRANTS = {(table, "SELECT") for table in DESIGNED_TABLES}


# --- helpers -------------------------------------------------------------------------------


def write_transfer(conn: Connection, payer: int, payee: int, cents: int) -> tuple[str, int]:
    """Write one balanced transfer (key, bulk payment, payment, debit, credit, balances).

    Returns the idempotency key and the bulk payment id. Uses only the ``app`` grants.
    """
    key = f"setup-{uuid4().hex}"
    conn.execute(
        text("INSERT INTO idempotency_keys (key, request_hash) VALUES (:k, 'hash')"), {"k": key}
    )
    bulk_id = conn.execute(
        text(
            "INSERT INTO bulk_payments (uuid, payer_firm_id, total_cents, idempotency_key) "
            "VALUES (:uuid, :payer, :total, :key) RETURNING id"
        ),
        {"uuid": uuid4(), "payer": payer, "total": cents, "key": key},
    ).scalar_one()
    payment_id = conn.execute(
        text(
            "INSERT INTO payments "
            "(payer_firm_id, payee_firm_id, amount_cents, description, bulk_payment_id) "
            "VALUES (:payer, :payee, :amount, 'Setup transfer', :bulk) RETURNING id"
        ),
        {"payer": payer, "payee": payee, "amount": cents, "bulk": bulk_id},
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO ledger_entries (bulk_payment_id, firm_id, payment_id, amount_cents) "
            "VALUES (:bulk, :payer, NULL, :debit), (:bulk, :payee, :payment, :credit)"
        ),
        {
            "bulk": bulk_id,
            "payer": payer,
            "payee": payee,
            "payment": payment_id,
            "debit": -cents,
            "credit": cents,
        },
    )
    conn.execute(
        text(
            "UPDATE firms SET balance_cents = balance_cents + v.delta "
            "FROM (VALUES (CAST(:payer AS bigint), CAST(:debit AS bigint)), "
            "             (CAST(:payee AS bigint), CAST(:credit AS bigint))) AS v(id, delta) "
            "WHERE firms.id = v.id"
        ),
        {"payer": payer, "payee": payee, "debit": -cents, "credit": cents},
    )
    return key, int(bulk_id)


def balances(conn: Connection, *firm_ids: int) -> list[int]:
    """Balances of ``firm_ids`` in the given order."""
    rows = conn.execute(
        text("SELECT id, balance_cents FROM firms WHERE id = ANY(:ids)"),
        {"ids": list(firm_ids)},
    ).tuples()
    by_id = {int(firm_id): int(cents) for firm_id, cents in rows}
    return [int(by_id[firm_id]) for firm_id in firm_ids]


@pytest.fixture
def committed_firms(migrated_database: None, owner_engine: Engine) -> tuple[int, int]:
    """Two committed firms (payer 10_000 cents, payee 0 cents) visible to the ``app`` role."""
    with owner_engine.begin() as conn:
        ids = conn.execute(
            text(
                "INSERT INTO firms (name, balance_cents, uuid, opening_balance_cents) "
                "VALUES ('Setup payer', 10000, :a, 10000), ('Setup payee', 0, :b, 0) "
                "RETURNING id"
            ),
            {"a": uuid4(), "b": uuid4()},
        ).scalars()
        payer, payee = (int(firm_id) for firm_id in ids)
    return payer, payee


# --- append-only trigger (every role, including the owner) ---------------------------------


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ledger_entries SET amount_cents = 999 WHERE id = :id",
        "DELETE FROM ledger_entries WHERE id = :id",
    ],
)
def test_owner_cannot_update_or_delete_a_ledger_entry_and_the_entry_is_unchanged(
    owner_conn: Connection, db_rejects: DbRejects, statement: str
) -> None:
    """The trigger rejects UPDATE and DELETE even for the table owner."""
    # Given a balanced transfer written by the owner
    payer = owner_conn.execute(
        text(
            "INSERT INTO firms (name, balance_cents, uuid, opening_balance_cents) "
            "VALUES ('P', 500, :a, 500), ('Q', 0, :b, 0) RETURNING id"
        ),
        {"a": uuid4(), "b": uuid4()},
    ).scalars()
    payer_id, payee_id = (int(firm_id) for firm_id in payer)
    _, bulk_id = write_transfer(owner_conn, payer_id, payee_id, 200)
    debit_id = owner_conn.execute(
        text("SELECT id FROM ledger_entries WHERE bulk_payment_id = :b AND amount_cents < 0"),
        {"b": bulk_id},
    ).scalar_one()

    # When the owner tries to change or remove the debit entry
    error = db_rejects(owner_conn, statement, {"id": debit_id})

    # Then the trigger raises its fixed message and both entries are unchanged
    assert (error.sqlstate, error.diag.message_primary) == (
        RAISE_EXCEPTION,
        "ledger_entries is append-only",
    )
    rows = owner_conn.execute(
        text(
            "SELECT firm_id, amount_cents FROM ledger_entries "
            "WHERE bulk_payment_id = :b ORDER BY id"
        ),
        {"b": bulk_id},
    ).all()
    assert [tuple(row) for row in rows] == [(payer_id, -200), (payee_id, 200)]


# --- catalog: roles, ownership, grants -----------------------------------------------------


@pytest.mark.parametrize(
    ("role", "expected"), [("app", APP_GRANTS), ("autotest_reader", READER_GRANTS)]
)
def test_role_has_exactly_the_designed_table_privileges(
    owner_conn: Connection, role: str, expected: set[tuple[str, str]]
) -> None:
    """The full privilege matrix (incl. PUBLIC grants) equals the design."""
    granted = {
        (table, privilege)
        for table in ALL_TABLES
        for privilege in PRIVILEGES
        if owner_conn.execute(
            text("SELECT has_table_privilege(:role, :table, :privilege)"),
            {"role": role, "table": f"public.{table}", "privilege": privilege},
        ).scalar_one()
    }
    assert granted == expected


# --- behaviour as the service account ------------------------------------------------------


def test_app_writes_a_balanced_transfer_with_only_its_grants(
    app_conn: Connection, committed_firms: tuple[int, int]
) -> None:
    """``app`` can write keys, bulk payments, payments, ledger entries and balances."""
    payer, payee = committed_firms

    key, bulk_id = write_transfer(app_conn, payer, payee, 2_500)
    app_conn.execute(
        text("UPDATE idempotency_keys SET outcome = CAST(:o AS jsonb) WHERE key = :k"),
        {"o": '{"status": 201}', "k": key},
    )

    assert balances(app_conn, payer, payee) == [7_500, 2_500]
    entries = app_conn.execute(
        text("SELECT count(*), sum(amount_cents) FROM ledger_entries WHERE bulk_payment_id = :b"),
        {"b": bulk_id},
    ).one()
    assert tuple(entries) == (2, 0)


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO firms (name, balance_cents, uuid, opening_balance_cents) "
        "VALUES ('Forged', 1000000, gen_random_uuid(), 1000000)",
        "UPDATE ledger_entries SET amount_cents = 1",
        "DELETE FROM ledger_entries",
        "UPDATE payments SET amount_cents = 1",
        "DELETE FROM bulk_payments",
        "DROP TRIGGER ledger_entries_no_update_delete ON ledger_entries",
    ],
)
def test_app_is_denied_everything_outside_its_grants(
    app_conn: Connection, db_rejects: DbRejects, statement: str
) -> None:
    """No firm creation, no UPDATE/DELETE on history, no DDL (one statement per class; the full
    privilege matrix is ``test_role_has_exactly_the_designed_table_privileges``)."""
    error = db_rejects(app_conn, statement)

    assert error.sqlstate == INSUFFICIENT_PRIVILEGE


def test_app_cannot_change_or_remove_its_own_ledger_entries(
    app_conn: Connection, db_rejects: DbRejects, committed_firms: tuple[int, int]
) -> None:
    # Given a transfer written by the service account
    payer, payee = committed_firms
    _, bulk_id = write_transfer(app_conn, payer, payee, 300)

    # When it tries to rewrite or delete the entries
    update_error = db_rejects(
        app_conn,
        "UPDATE ledger_entries SET amount_cents = 0 - amount_cents WHERE bulk_payment_id = :b",
        {"b": bulk_id},
    )
    delete_error = db_rejects(
        app_conn, "DELETE FROM ledger_entries WHERE bulk_payment_id = :b", {"b": bulk_id}
    )

    # Then both are denied and the entries are unchanged
    assert (update_error.sqlstate, delete_error.sqlstate) == (
        INSUFFICIENT_PRIVILEGE,
        INSUFFICIENT_PRIVILEGE,
    )
    rows = app_conn.execute(
        text(
            "SELECT firm_id, amount_cents FROM ledger_entries "
            "WHERE bulk_payment_id = :b ORDER BY id"
        ),
        {"b": bulk_id},
    ).all()
    assert [tuple(row) for row in rows] == [(payer, -300), (payee, 300)]
