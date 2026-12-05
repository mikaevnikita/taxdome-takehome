"""Migrations apply from a clean state and survive upgrade -> downgrade -> upgrade.

The round trip runs against the test database as its owner (``TEST_MIGRATIONS_DATABASE_URL``)
and ends at ``head`` again, so later tests see the full schema. Downgrading destroys every row.
``migrations/env.py`` reads ``MIGRATIONS_DATABASE_URL``; the tests point it at the test database.
"""

from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, text

pytestmark = pytest.mark.integration

DESIGNED_TABLES = {"firms", "idempotency_keys", "bulk_payments", "payments", "ledger_entries"}


def schema_state(conn: Connection) -> tuple[set[str], int, list[str]]:
    """Tables in ``public``, number of ``ledger_entries_append_only`` functions, revisions."""
    tables = set(
        conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars()
    )
    functions = conn.execute(
        text("SELECT count(*) FROM pg_proc WHERE proname = 'ledger_entries_append_only'")
    ).scalar_one()
    versions = (
        list(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
        if "alembic_version" in tables
        else []
    )
    return tables, int(functions), versions


def test_migration_history_is_linear_with_the_single_head_0001(alembic_config: Config) -> None:
    scripts = ScriptDirectory.from_config(alembic_config)

    assert scripts.get_heads() == ["0001"]
    assert [revision.revision for revision in scripts.walk_revisions()] == ["0001"]


@pytest.mark.timeout(60)
def test_upgrade_downgrade_upgrade_round_trip_restores_the_full_schema(
    migrated_database: None,
    alembic_config: Config,
    owner_database_url: str,
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``downgrade base`` removes everything 0001 created; ``upgrade head`` restores it."""
    monkeypatch.setenv("MIGRATIONS_DATABASE_URL", owner_database_url)
    owner_engine.dispose()

    # Given the migrated schema with one committed firm
    with owner_engine.begin() as conn:
        assert schema_state(conn) == (DESIGNED_TABLES | {"alembic_version"}, 1, ["0001"])
        conn.execute(
            text(
                "INSERT INTO firms (name, balance_cents, uuid, opening_balance_cents) "
                "VALUES ('Round trip', 1, :u, 1)"
            ),
            {"u": uuid4()},
        )
    owner_engine.dispose()

    # When downgrading to base
    command.downgrade(alembic_config, "base")

    # Then only the (empty) version table is left; the trigger function is gone
    with owner_engine.connect() as conn:
        assert schema_state(conn) == ({"alembic_version"}, 0, [])
    owner_engine.dispose()

    # When upgrading to head again
    command.upgrade(alembic_config, "head")

    # Then the schema, the trigger function and the grants are back, with no old data
    with owner_engine.connect() as conn:
        assert schema_state(conn) == (DESIGNED_TABLES | {"alembic_version"}, 1, ["0001"])
        assert conn.execute(text("SELECT count(*) FROM firms")).scalar_one() == 0
        app_can_insert_ledger = conn.execute(
            text("SELECT has_table_privilege('app', 'public.ledger_entries', 'INSERT')")
        ).scalar_one()
        assert app_can_insert_ledger is True


def test_migrations_refuse_to_run_without_the_owner_url(
    alembic_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``MIGRATIONS_DATABASE_URL`` has no fallback; the message names it."""
    monkeypatch.delenv("MIGRATIONS_DATABASE_URL", raising=False)

    with pytest.raises(SystemExit) as stopped:
        command.upgrade(alembic_config, "head")

    assert str(stopped.value) == (
        "MIGRATIONS_DATABASE_URL is not set; migrations need the database owner URL."
    )
