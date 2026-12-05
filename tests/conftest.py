"""Shared fixtures: the real PostgreSQL test database, migrated from a clean state.

Database layout: the tests use the separate database ``firm_payments_test`` in the same server,
reached through two URLs set in the ``dev`` container:

- ``TEST_MIGRATIONS_DATABASE_URL`` - the database owner; runs migrations, seed and fixtures;
- ``TEST_DATABASE_URL`` - the service account ``app`` with only the grants of migration ``0001``.

Missing variables fail the requesting test with a clear message (never skip silently). As a
safety guard, the owner URL must point at a database whose name ends with ``_test``, because the
fixtures downgrade the schema to ``base`` (destroying all data) before upgrading to ``head``.

Isolation:
- ``migrated_database`` (session) downgrades to ``base`` and upgrades to ``head`` once per run;
- ``clean_database`` (function) does the same again for tests that need an empty schema;
- ``owner_conn`` / ``app_conn`` (function) yield a connection inside a transaction that is always
  rolled back, so their writes never leak into other tests;
- tests that must commit (other connections have to see the rows) create firms with random
  uuids; the next session starts from a clean schema again.

Data helpers:
- ``create_firms`` (function) commits firms with random uuids and given balances;
- ``seeded_sample_firms`` (function) resets the schema and loads ``scripts/seed_sample.sql``;
- ``db_state`` (function) reads committed state as the owner (balances, row counts, stored keys,
  reconciliation) for API and integration tests.
"""

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, make_url, text

from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_SEED_FILE = REPO_ROOT / "scripts" / "seed_sample.sql"
SAMPLE_FIRMS = (
    Firm(id=1, uuid=UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"), balance=Money(5_000_000)),
    Firm(id=2, uuid=UUID("8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"), balance=Money(50_000)),
    Firm(id=3, uuid=UUID("e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"), balance=Money(200_000)),
)
"""Pinecrest, Lopez and Nair as seeded by scripts/seed_sample.sql (docs/REQ.md)."""
OWNER_URL_VARIABLE = "TEST_MIGRATIONS_DATABASE_URL"
APP_URL_VARIABLE = "TEST_DATABASE_URL"
MIGRATIONS_URL_VARIABLE = "MIGRATIONS_DATABASE_URL"  # read by migrations/env.py
SESSION_TIMEOUTS = (
    "SET LOCAL lock_timeout = '5s'",
    "SET LOCAL statement_timeout = '10s'",
)


def _required_env(name: str) -> str:
    """Return the environment variable ``name`` or fail the test with a clear message."""
    value = os.environ.get(name, "").strip()
    if not value:
        pytest.fail(f"{name} is not set; run the tests inside Docker with `make test`.")
    return value


@pytest.fixture(scope="session")
def owner_database_url() -> str:
    """Owner URL of the test database; refuses any database not named ``*_test``."""
    url = _required_env(OWNER_URL_VARIABLE)
    database = make_url(url).database or ""
    if not database.endswith("_test"):
        pytest.fail(f"{OWNER_URL_VARIABLE} must point at a *_test database, got {database!r}.")
    return url


@pytest.fixture(scope="session")
def app_database_url() -> str:
    """Service-account (``app``) URL of the test database."""
    return _required_env(APP_URL_VARIABLE)


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    """Alembic configuration from ``pyproject.toml`` (``[tool.alembic]``)."""
    return Config(toml_file=str(REPO_ROOT / "pyproject.toml"))


class Migrator:
    """Runs Alembic commands with ``MIGRATIONS_DATABASE_URL`` pointing at the test database."""

    def __init__(self, config: Config, owner_url: str) -> None:
        self._config = config
        self._owner_url = owner_url

    def upgrade(self, revision: str = "head") -> None:
        """Upgrade the test database to ``revision``."""
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv(MIGRATIONS_URL_VARIABLE, self._owner_url)
            command.upgrade(self._config, revision)

    def downgrade(self, revision: str = "base") -> None:
        """Downgrade the test database to ``revision`` (``base`` drops every table)."""
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv(MIGRATIONS_URL_VARIABLE, self._owner_url)
            command.downgrade(self._config, revision)

    def reset(self) -> None:
        """Bring the schema to a clean ``head``: downgrade to ``base``, then upgrade."""
        self.downgrade("base")
        self.upgrade("head")


@pytest.fixture(scope="session")
def migrate(alembic_config: Config, owner_database_url: str) -> Migrator:
    """Callable that runs ``upgrade``/``downgrade`` against the test database as the owner."""
    return Migrator(alembic_config, owner_database_url)


@pytest.fixture(scope="session")
def owner_engine(owner_database_url: str) -> Iterator[Engine]:
    """Engine connected as the database owner."""
    engine = create_engine(owner_database_url)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def app_engine(app_database_url: str) -> Iterator[Engine]:
    """Engine connected as the service account ``app``."""
    engine = create_engine(app_database_url)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def migrated_database(migrate: Migrator, owner_engine: Engine, app_engine: Engine) -> None:
    """Migrate the test database from a clean state once per session."""
    # Idle pooled connections hold no locks, but release them anyway before DROP TABLE.
    owner_engine.dispose()
    app_engine.dispose()
    migrate.reset()


@pytest.fixture
def clean_database(migrated_database: None, migrate: Migrator, owner_engine: Engine) -> None:
    """Give the test an empty schema at ``head`` (drops every row written by earlier tests)."""
    owner_engine.dispose()
    migrate.reset()


def _connection_in_rolled_back_transaction(engine: Engine) -> Iterator[Connection]:
    """Yield a connection inside a transaction with timeouts; always roll it back."""
    with engine.connect() as connection:
        transaction = connection.begin()
        for statement in SESSION_TIMEOUTS:
            connection.execute(text(statement))
        try:
            yield connection
        finally:
            if transaction.is_active:
                transaction.rollback()


@pytest.fixture
def create_firms(migrated_database: None, owner_engine: Engine) -> Callable[..., tuple[Firm, ...]]:
    """Factory: commit firms with the given balances (cents) and random uuids as the owner.

    ``opening_balance_cents`` equals the balance, so the database stays reconcilable. Returns
    the firms in argument order as domain ``Firm`` values (ids assigned by the database).
    """

    def create(*balances_cents: int) -> tuple[Firm, ...]:
        firms: list[Firm] = []
        with owner_engine.begin() as conn:
            for number, cents in enumerate(balances_cents):
                firm_uuid = uuid4()
                firm_id = conn.execute(
                    text(
                        "INSERT INTO firms (name, balance_cents, uuid, opening_balance_cents) "
                        "VALUES (:name, :cents, :uuid, :cents) RETURNING id"
                    ),
                    {"name": f"Test firm {number}", "cents": cents, "uuid": firm_uuid},
                ).scalar_one()
                firms.append(Firm(id=int(firm_id), uuid=firm_uuid, balance=Money(cents)))
        return tuple(firms)

    return create


@pytest.fixture
def seeded_sample_firms(clean_database: None, owner_database_url: str) -> tuple[Firm, ...]:
    """An empty schema loaded with ``scripts/seed_sample.sql`` exactly like ``make seed``.

    Returns Pinecrest ($50,000.00), Lopez ($500.00) and Nair ($2,000.00) of docs/REQ.md.
    """
    dsn = make_url(owner_database_url).set(drivername="postgresql")
    with psycopg.connect(dsn.render_as_string(hide_password=False), autocommit=True) as conn:
        conn.execute(SAMPLE_SEED_FILE.read_bytes())
    return SAMPLE_FIRMS


@pytest.fixture
def owner_conn(migrated_database: None, owner_engine: Engine) -> Iterator[Connection]:
    """Owner connection in a transaction that is rolled back after the test."""
    yield from _connection_in_rolled_back_transaction(owner_engine)


@pytest.fixture
def app_conn(migrated_database: None, app_engine: Engine) -> Iterator[Connection]:
    """Service-account connection in a transaction that is rolled back after the test."""
    yield from _connection_in_rolled_back_transaction(app_engine)


WRITTEN_TABLES = ("firms", "idempotency_keys", "bulk_payments", "payments", "ledger_entries")
"""Every table a bulk payment request may write (``firms`` through balance changes)."""


class DbState:
    """Reads of committed database state, shared by the API and integration tests.

    Every method opens its own connection on the given engine (the owner in ``db_state``), so it
    sees committed rows only. Statements use bound parameters; table names come from the fixed
    ``WRITTEN_TABLES`` tuple, never from input.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def balances(self, *firms: Firm) -> list[int]:
        """Committed balances (cents) of ``firms`` in argument order."""
        with self._engine.connect() as conn:
            rows = conn.execute(
                text("SELECT id, balance_cents FROM firms WHERE id = ANY(:ids)"),
                {"ids": [firm.id for firm in firms]},
            ).tuples()
            by_id = {int(firm_id): int(cents) for firm_id, cents in rows}
        return [by_id[firm.id] for firm in firms]

    def table_counts(self) -> dict[str, int]:
        """Row counts of every table the endpoint may write, ``firms`` included."""
        with self._engine.connect() as conn:
            return {
                table: int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608
                for table in WRITTEN_TABLES
            }

    def rows_written_for(self, *firms: Firm) -> tuple[int, int, int]:
        """Counts of bulk payments (by payer), payments and ledger entries touching ``firms``."""
        ids = [firm.id for firm in firms]
        with self._engine.connect() as conn:
            bulk = conn.execute(
                text("SELECT count(*) FROM bulk_payments WHERE payer_firm_id = ANY(:ids)"),
                {"ids": ids},
            ).scalar_one()
            payments = conn.execute(
                text(
                    "SELECT count(*) FROM payments "
                    "WHERE payer_firm_id = ANY(:ids) OR payee_firm_id = ANY(:ids)"
                ),
                {"ids": ids},
            ).scalar_one()
            entries = conn.execute(
                text("SELECT count(*) FROM ledger_entries WHERE firm_id = ANY(:ids)"),
                {"ids": ids},
            ).scalar_one()
        return int(bulk), int(payments), int(entries)

    def unreconciled_firms(self, *firms: Firm) -> list[tuple[int, int, int]]:
        """Firms among ``firms`` whose balance != opening + sum(entries): ``(id, balance,
        derived)``; an empty list means every given firm reconciles."""
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT f.id, f.balance_cents, "
                    "       f.opening_balance_cents + COALESCE(SUM(l.amount_cents), 0) "
                    "FROM firms f LEFT JOIN ledger_entries l ON l.firm_id = f.id "
                    "WHERE f.id = ANY(:ids) "
                    "GROUP BY f.id, f.balance_cents, f.opening_balance_cents "
                    "HAVING f.balance_cents <> "
                    "       f.opening_balance_cents + COALESCE(SUM(l.amount_cents), 0)"
                ),
                {"ids": [firm.id for firm in firms]},
            ).tuples()
            return [(int(i), int(b), int(d)) for i, b, d in rows]

    def stored_key(self, key: str) -> list[tuple[str, Any]]:
        """``(request_hash, outcome JSON or None)`` stored for ``key`` (0 or 1 rows)."""
        with self._engine.connect() as conn:
            rows = conn.execute(
                text("SELECT request_hash, outcome FROM idempotency_keys WHERE key = :k"),
                {"k": key},
            ).tuples()
            return [(str(stored_hash), outcome) for stored_hash, outcome in rows]

    def bulk_payment_count(self, key: str) -> int:
        """Number of bulk payments stored under the idempotency ``key`` (0 or 1)."""
        with self._engine.connect() as conn:
            return int(
                conn.execute(
                    text("SELECT count(*) FROM bulk_payments WHERE idempotency_key = :k"),
                    {"k": key},
                ).scalar_one()
            )


@pytest.fixture
def db_state(migrated_database: None, owner_engine: Engine) -> DbState:
    """Committed-state reads (``DbState``) as the database owner."""
    return DbState(owner_engine)
