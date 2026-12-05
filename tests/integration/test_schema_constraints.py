"""The database itself guards the invariants (CHECK, UNIQUE, non-cascading FK).

Runs as the database owner inside a transaction that is rolled back after each test. Every
rejected statement runs in a savepoint (``db_rejects``); the test then proves that nothing was
written. Plain catalog facts (NOT NULL per column, identity, defaults, ordinary foreign keys) are
not repeated here: column drift is caught by ``test_table_definitions_mirror_migrations.py``.
Bounds: balance and opening balance 0..9_000_000_000_000_000_000 cents, payment amount
1..100_000_000_000 cents, description 1..500 characters, payer <> payee, idempotency key
``^[A-Za-z0-9_-]{1,64}$``, ledger amount <> 0, bulk payment total > 0.
"""

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from sqlalchemy import Connection, text

pytestmark = pytest.mark.integration

MAX_BALANCE_CENTS = 9_000_000_000_000_000_000
MAX_PAYMENT_CENTS = 100_000_000_000
CHECK_VIOLATION = "23514"
FOREIGN_KEY_VIOLATION = "23503"
UNIQUE_VIOLATION = "23505"
DbRejects = Callable[..., psycopg.Error]
"""The ``db_rejects`` fixture of ``tests/integration/conftest.py``."""


# --- helpers (bound parameters only) -------------------------------------------------------


def insert_firm(
    conn: Connection,
    balance_cents: int = 100_000,
    opening_balance_cents: int | None = None,
    firm_uuid: UUID | None = None,
) -> int:
    """Insert a firm (opening balance defaults to the balance) and return its id."""
    return int(
        conn.execute(
            text(
                "INSERT INTO firms (name, balance_cents, uuid, opening_balance_cents) "
                "VALUES ('Test firm', :balance, :uuid, :opening) RETURNING id"
            ),
            {
                "balance": balance_cents,
                "uuid": firm_uuid or uuid4(),
                "opening": balance_cents
                if opening_balance_cents is None
                else opening_balance_cents,
            },
        ).scalar_one()
    )


def insert_key(conn: Connection, key: str | None = None) -> str:
    """Insert an idempotency key (random when not given) and return it."""
    value = key if key is not None else f"setup-{uuid4().hex}"
    conn.execute(
        text("INSERT INTO idempotency_keys (key, request_hash) VALUES (:key, 'hash')"),
        {"key": value},
    )
    return value


def insert_bulk_payment(
    conn: Connection,
    payer_id: int,
    total_cents: int = 100,
    key: str | None = None,
    bulk_uuid: UUID | None = None,
) -> int:
    """Insert a bulk payment (with a fresh idempotency key unless given) and return its id."""
    return int(
        conn.execute(
            text(
                "INSERT INTO bulk_payments (uuid, payer_firm_id, total_cents, idempotency_key) "
                "VALUES (:uuid, :payer, :total, :key) RETURNING id"
            ),
            {
                "uuid": bulk_uuid or uuid4(),
                "payer": payer_id,
                "total": total_cents,
                "key": key if key is not None else insert_key(conn),
            },
        ).scalar_one()
    )


def insert_payment(
    conn: Connection,
    payer_id: int,
    payee_id: int,
    bulk_id: int,
    *,
    amount_cents: int = 100,
    description: str = "Test payment",
) -> int:
    """Insert a payment row and return its id."""
    return int(
        conn.execute(
            text(
                "INSERT INTO payments "
                "(payer_firm_id, payee_firm_id, amount_cents, description, bulk_payment_id) "
                "VALUES (:payer, :payee, :amount, :description, :bulk) RETURNING id"
            ),
            {
                "payer": payer_id,
                "payee": payee_id,
                "amount": amount_cents,
                "description": description,
                "bulk": bulk_id,
            },
        ).scalar_one()
    )


def count(conn: Connection, sql: str, params: dict[str, Any]) -> int:
    """Return the single integer of a ``SELECT count(*)`` query."""
    return int(conn.execute(text(sql), params).scalar_one())


INSERT_FIRM_SQL = (
    "INSERT INTO firms (name, balance_cents, uuid, opening_balance_cents) "
    "VALUES (:name, :balance, :uuid, :opening)"
)


# --- firms ---------------------------------------------------------------------------------


@pytest.mark.parametrize("cents", [0, MAX_BALANCE_CENTS])
def test_firm_accepts_balance_and_opening_balance_at_the_bounds(
    owner_conn: Connection, cents: int
) -> None:
    firm_id = insert_firm(owner_conn, balance_cents=cents, opening_balance_cents=cents)

    row = owner_conn.execute(
        text("SELECT balance_cents, opening_balance_cents FROM firms WHERE id = :id"),
        {"id": firm_id},
    ).one()
    assert tuple(row) == (cents, cents)


@pytest.mark.parametrize("cents", [-1, MAX_BALANCE_CENTS + 1])
@pytest.mark.parametrize(
    ("column", "constraint"),
    [
        ("balance", "firms_balance_cents_check"),
        ("opening", "firms_opening_balance_cents_check"),
    ],
)
def test_firm_rejects_balance_outside_the_bounds_and_writes_nothing(
    owner_conn: Connection, db_rejects: DbRejects, cents: int, column: str, constraint: str
) -> None:
    # Given a firm row whose balance (or opening balance) is out of bounds
    firm_uuid = uuid4()
    params: dict[str, Any] = {"name": "Bad", "balance": 10, "uuid": firm_uuid, "opening": 10}
    params[column] = cents

    # When it is inserted
    error = db_rejects(owner_conn, INSERT_FIRM_SQL, params)

    # Then the named CHECK rejects it and no row exists
    assert (error.sqlstate, error.diag.constraint_name) == (CHECK_VIOLATION, constraint)
    assert count(owner_conn, "SELECT count(*) FROM firms WHERE uuid = :u", {"u": firm_uuid}) == 0


def test_debit_that_would_make_a_balance_negative_is_rejected_and_balance_is_unchanged(
    owner_conn: Connection,
    db_rejects: DbRejects,
) -> None:
    """The database is the last line of defence against overspending."""
    firm_id = insert_firm(owner_conn, balance_cents=500)

    error = db_rejects(
        owner_conn,
        "UPDATE firms SET balance_cents = balance_cents - 501 WHERE id = :id",
        {"id": firm_id},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (
        CHECK_VIOLATION,
        "firms_balance_cents_check",
    )
    balance = owner_conn.execute(
        text("SELECT balance_cents FROM firms WHERE id = :id"), {"id": firm_id}
    ).scalar_one()
    assert balance == 500


def test_credit_that_would_exceed_the_balance_limit_is_rejected_and_balance_is_unchanged(
    owner_conn: Connection,
    db_rejects: DbRejects,
) -> None:
    """A balance can reach MAX_BALANCE_CENTS but never pass it."""
    firm_id = insert_firm(owner_conn, balance_cents=MAX_BALANCE_CENTS - 1)
    owner_conn.execute(
        text("UPDATE firms SET balance_cents = balance_cents + 1 WHERE id = :id"), {"id": firm_id}
    )

    error = db_rejects(
        owner_conn,
        "UPDATE firms SET balance_cents = balance_cents + 1 WHERE id = :id",
        {"id": firm_id},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (
        CHECK_VIOLATION,
        "firms_balance_cents_check",
    )
    balance = owner_conn.execute(
        text("SELECT balance_cents FROM firms WHERE id = :id"), {"id": firm_id}
    ).scalar_one()
    assert balance == MAX_BALANCE_CENTS


def test_firm_uuid_is_unique(owner_conn: Connection, db_rejects: DbRejects) -> None:
    firm_uuid = uuid4()
    insert_firm(owner_conn, firm_uuid=firm_uuid)

    error = db_rejects(
        owner_conn,
        INSERT_FIRM_SQL,
        {"name": "Twin", "balance": 1, "uuid": firm_uuid, "opening": 1},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (UNIQUE_VIOLATION, "firms_uuid_key")
    assert count(owner_conn, "SELECT count(*) FROM firms WHERE uuid = :u", {"u": firm_uuid}) == 1


def test_firm_uuid_matches_regardless_of_letter_case(owner_conn: Connection) -> None:
    """The native UUID type compares case-insensitively.

    The uuid has letters in every group and is not a seeded sample firm's uuid, so the test does
    not depend on which committed firms earlier tests left behind."""
    firm_uuid = UUID("a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d")
    firm_id = insert_firm(owner_conn, firm_uuid=firm_uuid)

    found = owner_conn.execute(
        text("SELECT id FROM firms WHERE uuid = CAST(:u AS uuid)"),
        {"u": str(firm_uuid).upper()},
    ).scalar_one()

    assert found == firm_id


# --- idempotency keys ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    ["AZaz09_-", "x" * 64, "3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"],
)
def test_idempotency_key_accepts_the_designed_alphabet_up_to_64_characters(
    owner_conn: Connection, key: str
) -> None:
    """Keys of 1..64 characters from ``A-Z a-z 0-9 _ -`` (a UUID fits)."""
    insert_key(owner_conn, key)

    stored = owner_conn.execute(
        text("SELECT key FROM idempotency_keys WHERE key = :k"), {"k": key}
    ).scalar_one()
    assert stored == key


@pytest.mark.parametrize(
    "key",
    ["", "x" * 65, "abc\n"],
)
def test_idempotency_key_rejects_empty_too_long_and_foreign_characters(
    owner_conn: Connection, db_rejects: DbRejects, key: str
) -> None:
    """Anything outside ``^[A-Za-z0-9_-]{1,64}$`` violates the CHECK."""
    error = db_rejects(
        owner_conn,
        "INSERT INTO idempotency_keys (key, request_hash) VALUES (:k, 'hash')",
        {"k": key},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (
        CHECK_VIOLATION,
        "idempotency_keys_key_check",
    )
    assert (
        count(owner_conn, "SELECT count(*) FROM idempotency_keys WHERE key = :k", {"k": key}) == 0
    )


def test_idempotency_key_is_the_primary_key(owner_conn: Connection, db_rejects: DbRejects) -> None:
    """The same key cannot be claimed twice."""
    key = insert_key(owner_conn)

    error = db_rejects(
        owner_conn,
        "INSERT INTO idempotency_keys (key, request_hash) VALUES (:k, 'other')",
        {"k": key},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (
        UNIQUE_VIOLATION,
        "idempotency_keys_pkey",
    )
    hashes = owner_conn.execute(
        text("SELECT request_hash FROM idempotency_keys WHERE key = :k"), {"k": key}
    ).scalars()
    assert list(hashes) == ["hash"]


# --- bulk payments -------------------------------------------------------------------------


@pytest.mark.parametrize("total", [0, -1])
def test_bulk_payment_rejects_a_total_that_is_not_positive(
    owner_conn: Connection, db_rejects: DbRejects, total: int
) -> None:
    payer = insert_firm(owner_conn)
    key = insert_key(owner_conn)

    error = db_rejects(
        owner_conn,
        "INSERT INTO bulk_payments (uuid, payer_firm_id, total_cents, idempotency_key) "
        "VALUES (:uuid, :payer, :total, :key)",
        {"uuid": uuid4(), "payer": payer, "total": total, "key": key},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (
        CHECK_VIOLATION,
        "bulk_payments_total_cents_check",
    )
    assert (
        count(
            owner_conn, "SELECT count(*) FROM bulk_payments WHERE payer_firm_id = :p", {"p": payer}
        )
        == 0
    )


def test_bulk_payment_accepts_a_total_of_one_cent(owner_conn: Connection) -> None:
    payer = insert_firm(owner_conn)
    bulk_id = insert_bulk_payment(owner_conn, payer, total_cents=1)

    total = owner_conn.execute(
        text("SELECT total_cents FROM bulk_payments WHERE id = :id"), {"id": bulk_id}
    ).scalar_one()
    assert total == 1


def test_one_idempotency_key_links_to_at_most_one_bulk_payment(
    owner_conn: Connection, db_rejects: DbRejects
) -> None:
    """``UNIQUE (idempotency_key)`` on bulk_payments: money moves at most once per key."""
    payer = insert_firm(owner_conn)
    key = insert_key(owner_conn)
    insert_bulk_payment(owner_conn, payer, key=key)

    error = db_rejects(
        owner_conn,
        "INSERT INTO bulk_payments (uuid, payer_firm_id, total_cents, idempotency_key) "
        "VALUES (:uuid, :payer, 100, :key)",
        {"uuid": uuid4(), "payer": payer, "key": key},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (
        UNIQUE_VIOLATION,
        "bulk_payments_idempotency_key_key",
    )
    assert (
        count(
            owner_conn, "SELECT count(*) FROM bulk_payments WHERE idempotency_key = :k", {"k": key}
        )
        == 1
    )


def test_bulk_payment_uuid_is_unique(owner_conn: Connection, db_rejects: DbRejects) -> None:
    payer = insert_firm(owner_conn)
    bulk_uuid = uuid4()
    insert_bulk_payment(owner_conn, payer, bulk_uuid=bulk_uuid)

    error = db_rejects(
        owner_conn,
        "INSERT INTO bulk_payments (uuid, payer_firm_id, total_cents, idempotency_key) "
        "VALUES (:uuid, :payer, 100, :key)",
        {"uuid": bulk_uuid, "payer": payer, "key": insert_key(owner_conn)},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (
        UNIQUE_VIOLATION,
        "bulk_payments_uuid_key",
    )


# --- payments ------------------------------------------------------------------------------


@pytest.mark.parametrize("amount", [1, MAX_PAYMENT_CENTS])
def test_payment_accepts_amounts_within_the_bounds(owner_conn: Connection, amount: int) -> None:
    """1 cent .. $1,000,000,000.00 per payment."""
    payer, payee = insert_firm(owner_conn), insert_firm(owner_conn)
    bulk_id = insert_bulk_payment(owner_conn, payer, total_cents=amount)

    payment_id = insert_payment(owner_conn, payer, payee, bulk_id, amount_cents=amount)

    stored = owner_conn.execute(
        text("SELECT amount_cents FROM payments WHERE id = :id"), {"id": payment_id}
    ).scalar_one()
    assert stored == amount


@pytest.mark.parametrize("amount", [0, -1, -MAX_PAYMENT_CENTS, MAX_PAYMENT_CENTS + 1])
def test_payment_rejects_amounts_outside_the_bounds_and_writes_nothing(
    owner_conn: Connection, db_rejects: DbRejects, amount: int
) -> None:
    payer, payee = insert_firm(owner_conn), insert_firm(owner_conn)
    bulk_id = insert_bulk_payment(owner_conn, payer)

    error = db_rejects(
        owner_conn,
        "INSERT INTO payments "
        "(payer_firm_id, payee_firm_id, amount_cents, description, bulk_payment_id) "
        "VALUES (:payer, :payee, :amount, 'x', :bulk)",
        {"payer": payer, "payee": payee, "amount": amount, "bulk": bulk_id},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (
        CHECK_VIOLATION,
        "payments_amount_cents_check",
    )
    assert (
        count(
            owner_conn, "SELECT count(*) FROM payments WHERE bulk_payment_id = :b", {"b": bulk_id}
        )
        == 0
    )


@pytest.mark.parametrize("description", ["x", "é" * 500])
def test_payment_accepts_descriptions_of_1_to_500_characters(
    owner_conn: Connection, description: str
) -> None:
    """The limit counts characters, not bytes (500 two-byte characters fit)."""
    payer, payee = insert_firm(owner_conn), insert_firm(owner_conn)
    bulk_id = insert_bulk_payment(owner_conn, payer)

    payment_id = insert_payment(owner_conn, payer, payee, bulk_id, description=description)

    stored = owner_conn.execute(
        text("SELECT description FROM payments WHERE id = :id"), {"id": payment_id}
    ).scalar_one()
    assert stored == description


@pytest.mark.parametrize("description", ["", "x" * 501, "é" * 501])
def test_payment_rejects_an_empty_or_too_long_description(
    owner_conn: Connection, db_rejects: DbRejects, description: str
) -> None:
    """``char_length(description) BETWEEN 1 AND 500``."""
    payer, payee = insert_firm(owner_conn), insert_firm(owner_conn)
    bulk_id = insert_bulk_payment(owner_conn, payer)

    error = db_rejects(
        owner_conn,
        "INSERT INTO payments "
        "(payer_firm_id, payee_firm_id, amount_cents, description, bulk_payment_id) "
        "VALUES (:payer, :payee, 100, :description, :bulk)",
        {"payer": payer, "payee": payee, "description": description, "bulk": bulk_id},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (
        CHECK_VIOLATION,
        "payments_description_check",
    )


def test_payment_rejects_a_firm_paying_itself(
    owner_conn: Connection, db_rejects: DbRejects
) -> None:
    """``CHECK (payer_firm_id <> payee_firm_id)``."""
    firm = insert_firm(owner_conn)
    bulk_id = insert_bulk_payment(owner_conn, firm)

    error = db_rejects(
        owner_conn,
        "INSERT INTO payments "
        "(payer_firm_id, payee_firm_id, amount_cents, description, bulk_payment_id) "
        "VALUES (:firm, :firm, 100, 'self', :bulk)",
        {"firm": firm, "bulk": bulk_id},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (CHECK_VIOLATION, "payments_check")
    assert (
        count(
            owner_conn, "SELECT count(*) FROM payments WHERE bulk_payment_id = :b", {"b": bulk_id}
        )
        == 0
    )


def test_firm_referenced_by_a_payment_cannot_be_deleted(
    owner_conn: Connection, db_rejects: DbRejects
) -> None:
    """References never cascade; history cannot disappear with a firm."""
    payer, payee = insert_firm(owner_conn), insert_firm(owner_conn)
    insert_payment(owner_conn, payer, payee, insert_bulk_payment(owner_conn, payer))

    error = db_rejects(owner_conn, "DELETE FROM firms WHERE id = :id", {"id": payee})

    assert (error.sqlstate, error.diag.constraint_name) == (
        FOREIGN_KEY_VIOLATION,
        "payments_payee_firm_id_fkey",
    )
    assert count(owner_conn, "SELECT count(*) FROM firms WHERE id = :id", {"id": payee}) == 1


# --- ledger entries ------------------------------------------------------------------------


def test_ledger_entry_rejects_a_zero_amount_and_writes_nothing(
    owner_conn: Connection, db_rejects: DbRejects
) -> None:
    """``CHECK (amount_cents <> 0)``."""
    firm = insert_firm(owner_conn)
    bulk_id = insert_bulk_payment(owner_conn, firm)

    error = db_rejects(
        owner_conn,
        "INSERT INTO ledger_entries (bulk_payment_id, firm_id, amount_cents) "
        "VALUES (:bulk, :firm, 0)",
        {"bulk": bulk_id, "firm": firm},
    )

    assert (error.sqlstate, error.diag.constraint_name) == (
        CHECK_VIOLATION,
        "ledger_entries_amount_cents_check",
    )
    assert (
        count(
            owner_conn,
            "SELECT count(*) FROM ledger_entries WHERE bulk_payment_id = :b",
            {"b": bulk_id},
        )
        == 0
    )
