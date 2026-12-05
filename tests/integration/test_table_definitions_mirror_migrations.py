"""``infrastructure/tables.py`` mirrors migration ``0001`` (no drift).

The SQLAlchemy Core tables are used only to build queries; the migration is the source of
truth. Each table's columns (order, SQL type, nullability), primary key, unique columns and
foreign keys must equal what the database reports after ``alembic upgrade head``.
"""

import pytest
from sqlalchemy import Engine, inspect
from sqlalchemy.dialects import postgresql

from firm_payments.infrastructure import tables

pytestmark = pytest.mark.integration

DIALECT = postgresql.dialect()  # type: ignore[no-untyped-call]


def test_tables_module_defines_exactly_the_designed_tables() -> None:
    assert set(tables.metadata.tables) == {
        "firms",
        "idempotency_keys",
        "bulk_payments",
        "payments",
        "ledger_entries",
    }


@pytest.mark.parametrize("name", sorted(tables.metadata.tables))
def test_table_definition_matches_the_migrated_columns(
    migrated_database: None, owner_engine: Engine, name: str
) -> None:
    table = tables.metadata.tables[name]
    reflected = inspect(owner_engine).get_columns(name)

    defined = [
        (column.name, column.type.compile(dialect=DIALECT), column.nullable)
        for column in table.columns
    ]
    actual = [
        (column["name"], column["type"].compile(dialect=DIALECT), column["nullable"])
        for column in reflected
    ]
    assert defined == actual


@pytest.mark.parametrize("name", sorted(tables.metadata.tables))
def test_table_definition_matches_the_migrated_keys(
    migrated_database: None, owner_engine: Engine, name: str
) -> None:
    table = tables.metadata.tables[name]
    inspector = inspect(owner_engine)

    defined_pk = [column.name for column in table.primary_key.columns]
    defined_unique = sorted(column.name for column in table.columns if column.unique)
    defined_fks = sorted(
        (fk.parent.name, fk.column.table.name, fk.column.name) for fk in table.foreign_keys
    )

    actual_pk = inspector.get_pk_constraint(name)["constrained_columns"]
    actual_unique = sorted(
        constraint["column_names"][0] for constraint in inspector.get_unique_constraints(name)
    )
    actual_fks = sorted(
        (fk["constrained_columns"][0], fk["referred_table"], fk["referred_columns"][0])
        for fk in inspector.get_foreign_keys(name)
    )
    assert (defined_pk, defined_unique, defined_fks) == (actual_pk, actual_unique, actual_fks)
