"""Shared fixtures: the real PostgreSQL test database, migrated from a clean state.

Database layout: the tests use the separate database ``firm_payments_test`` in the same server,
reached through two URLs set in the ``dev`` container:

- ``TEST_MIGRATIONS_DATABASE_URL`` - the database owner; runs migrations, seed and fixtures;
- ``TEST_DATABASE_URL`` - the service account ``app`` with only the grants of migration ``0001``.

Missing variables fail the requesting test with a clear message (never skip silently). As a
safety guard, the owner URL must point at a database whose name ends with ``_test``, because the
fixtures drop every table before migrating to ``head``.

Isolation:
- ``migrated_database`` (session) drops every table of the ``public`` schema (whatever revision
  left them) and upgrades to ``head`` once per run;
- ``seeded_sample_firms`` (function) does the same again and loads ``scripts/seed_sample.sql``,
  so the sample firms have ids 1..3 and the first payment gets id 1;
- every other test commits firms with random uuids (``create_firms``) and only looks at rows
  that touch its own firms.

``DbState`` reads committed state as the owner and holds the balance check of
docs/architecture.md section 10.
"""

import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, make_url, text

from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_SEED_FILE = REPO_ROOT / "scripts" / "seed_sample.sql"
SAMPLE_REQUEST_FILE = REPO_ROOT / "scripts" / "sample_request.json"
SAMPLE_FIRMS = (
    Firm(id=1, uuid=UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"), balance=Money(5_000_000)),
    Firm(id=2, uuid=UUID("8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"), balance=Money(50_000)),
    Firm(id=3, uuid=UUID("e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"), balance=Money(200_000)),
)
"""Pinecrest, Lopez and Nair as seeded by the task's statement (scripts/seed_sample.sql)."""
OWNER_URL_VARIABLE = "TEST_MIGRATIONS_DATABASE_URL"
APP_URL_VARIABLE = "TEST_DATABASE_URL"
MIGRATIONS_URL_VARIABLE = "MIGRATIONS_DATABASE_URL"  # read by migrations/env.py

CreateFirms = Callable[..., tuple[Firm, ...]]
"""Type of the ``create_firms`` fixture: ``(*balances_cents) -> firms in argument order``."""


def _required_env(name: str) -> str:
    """Return the environment variable ``name`` or fail the test with a clear message."""
    value = os.environ.get(name, "").strip()
    if not value:
        pytest.fail(f"{name} is not set; run the tests inside Docker with `make test`.")
    return value


def task_seed_statement(seed: str) -> str:
    """The task's ``INSERT INTO firms`` statement in the seed script ``seed``, as written."""
    match = re.search(r"^INSERT INTO firms .*?;$", seed, re.DOTALL | re.MULTILINE)
    assert match is not None, "scripts/seed_sample.sql has no INSERT INTO firms statement"
    return match.group(0)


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
def owner_engine(owner_database_url: str) -> Iterator[Engine]:
    """Engine connected as the database owner."""
    engine = create_engine(owner_database_url)
    yield engine
    engine.dispose()


def _reset_schema(owner_engine: Engine, owner_database_url: str) -> None:
    """Drop every table in ``public`` (including ``alembic_version``), then upgrade to head."""
    owner_engine.dispose()
    with owner_engine.begin() as conn:
        names = conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
        quoted = [conn.dialect.identifier_preparer.quote(str(name)) for name in names]
        if quoted:
            conn.execute(text(f"DROP TABLE {', '.join(quoted)} CASCADE"))
    config = Config(toml_file=str(REPO_ROOT / "pyproject.toml"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(MIGRATIONS_URL_VARIABLE, owner_database_url)
        command.upgrade(config, "head")
    owner_engine.dispose()


@pytest.fixture(scope="session")
def migrated_database(owner_engine: Engine, owner_database_url: str) -> None:
    """Migrate the test database from a clean state once per session."""
    _reset_schema(owner_engine, owner_database_url)


@pytest.fixture
def create_firms(migrated_database: None, owner_engine: Engine) -> CreateFirms:
    """Factory: commit firms with the given balances (cents) and random uuids as the owner.

    Returns the firms in argument order; their ``balance`` is the starting balance.
    """

    def create(*balances_cents: int) -> tuple[Firm, ...]:
        firms: list[Firm] = []
        with owner_engine.begin() as conn:
            for number, cents in enumerate(balances_cents):
                firm_uuid = uuid4()
                firm_id = conn.execute(
                    text(
                        "INSERT INTO firms (name, balance_cents, uuid) "
                        "VALUES (:name, :cents, :uuid) RETURNING id"
                    ),
                    {"name": f"Test firm {number}", "cents": cents, "uuid": firm_uuid},
                ).scalar_one()
                firms.append(Firm(id=int(firm_id), uuid=firm_uuid, balance=Money(cents)))
        return tuple(firms)

    return create


@pytest.fixture
def seeded_sample_firms(
    migrated_database: None, owner_engine: Engine, owner_database_url: str
) -> tuple[Firm, ...]:
    """An empty schema loaded with ``scripts/seed_sample.sql`` exactly like ``make seed``.

    The file must contain the task's ``INSERT INTO firms`` statement. Returns Pinecrest
    ($50,000.00), Lopez ($500.00) and Nair ($2,000.00).
    """
    seed = SAMPLE_SEED_FILE.read_text(encoding="utf-8")
    assert task_seed_statement(seed).startswith("INSERT INTO firms (id, name, balance_cents, uuid)")
    _reset_schema(owner_engine, owner_database_url)
    dsn = make_url(owner_database_url).set(drivername="postgresql")
    with psycopg.connect(dsn.render_as_string(hide_password=False), autocommit=True) as conn:
        conn.execute(seed.encode())
    return SAMPLE_FIRMS


TABLES = ("firms", "payments", "payment_requests", "payment_request_payments")
"""Every table a bulk payment request may write (``firms`` through balance changes)."""


class DbState:
    """Reads of committed database state as the owner; bound parameters only."""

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
        """Row counts of every table the endpoint may write (names from the fixed ``TABLES``)."""
        with self._engine.connect() as conn:
            return {
                table: int(conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608
                for table in TABLES
            }

    def payments(self, *firms: Firm) -> list[tuple[int, int, int, int, str]]:
        """``(id, payer id, payee id, cents, description)`` of payments touching ``firms``."""
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, payer_firm_id, payee_firm_id, amount_cents, description "
                    "FROM payments WHERE payer_firm_id = ANY(:ids) OR payee_firm_id = ANY(:ids) "
                    "ORDER BY id"
                ),
                {"ids": [firm.id for firm in firms]},
            ).tuples()
            return [(int(i), int(a), int(b), int(c), str(d)) for i, a, b, c, d in rows]

    def requests(self, *payers: Firm) -> list[tuple[int, str, str, Any, int, Any]]:
        """``(payer id, key, kind, request, status, response)`` stored for ``payers``, by id."""
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT payer_firm_id, idempotency_key, kind, request, status_code, response "
                    "FROM payment_requests WHERE payer_firm_id = ANY(:ids) ORDER BY id"
                ),
                {"ids": [firm.id for firm in payers]},
            ).tuples()
            return [(int(p), str(k), str(kind), r, int(s), b) for p, k, kind, r, s, b in rows]

    def links(self, payer: Firm, key: str) -> list[int]:
        """Ids of the payments linked to the request of ``payer`` stored under ``key``."""
        with self._engine.connect() as conn:
            return [
                int(payment_id)
                for payment_id in conn.execute(
                    text(
                        "SELECT l.payment_id FROM payment_request_payments l "
                        "JOIN payment_requests r ON r.id = l.payment_request_id "
                        "WHERE r.payer_firm_id = :payer AND r.idempotency_key = :key "
                        "ORDER BY l.payment_id"
                    ),
                    {"payer": payer.id, "key": key},
                ).scalars()
            ]

    def set_balance(self, firm: Firm, cents: int) -> None:
        """Change a balance outside the service (e.g. a client's invoice payment)."""
        with self._engine.begin() as conn:
            conn.execute(
                text("UPDATE firms SET balance_cents = :cents WHERE id = :id"),
                {"cents": cents, "id": firm.id},
            )

    def assert_balance_check(self, *firms: Firm) -> None:
        """Balance check (docs/architecture.md section 10) from the firms' starting balances.

        ``firms`` must be every firm the requests touched, created by the test. For every firm:
        ``balance = start + received - paid`` over ``payments``; no balance is negative; the sum
        of all balances is unchanged.
        """
        ids = [firm.id for firm in firms]
        with self._engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT f.id, f.balance_cents, "
                    "  COALESCE((SELECT sum(amount_cents) FROM payments "
                    "            WHERE payee_firm_id = f.id), 0), "
                    "  COALESCE((SELECT sum(amount_cents) FROM payments "
                    "            WHERE payer_firm_id = f.id), 0) "
                    "FROM firms f WHERE f.id = ANY(:ids)"
                ),
                {"ids": ids},
            ).tuples()
            actual = {int(i): (int(b), int(r), int(p)) for i, b, r, p in rows}
        assert sorted(actual) == sorted(ids)
        for firm in firms:
            balance, received, paid = actual[firm.id]
            assert balance == firm.balance.cents + received - paid, (firm, balance, received, paid)
            assert balance >= 0, (firm, balance)
        assert sum(value[0] for value in actual.values()) == sum(f.balance.cents for f in firms)


@pytest.fixture
def db_state(migrated_database: None, owner_engine: Engine) -> DbState:
    """Committed-state reads (``DbState``) as the database owner."""
    return DbState(owner_engine)
