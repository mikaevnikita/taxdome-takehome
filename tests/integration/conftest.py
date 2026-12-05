"""Fixtures shared by the integration tests (real PostgreSQL, see ``tests/conftest.py``).

- ``use_case``: ``MakeBulkPayment`` wired to ``SqlUnitOfWork`` as the service account ``app``,
  exactly as ``main.build_app`` wires it;
- ``db_rejects``: runs one statement in a savepoint, expects the database to reject it and
  returns the driver error (``sqlstate``, ``diag``) for exact assertions;
- ``service_engine``: ``service_engine(pool_size)`` builds an engine with
  ``infrastructure.db.create_db_engine`` as the service account ``app``, so it has the service's
  pool and per-connection timeouts (``lock_timeout``, ``statement_timeout``); each engine stands
  for one service instance and is disposed after the test. ``service_engine(pool_size, url)``
  uses another URL (e.g. an unreachable database).

Test modules cannot import each other (``--import-mode=importlib``), so shared helpers are
fixtures. Modules annotate ``db_rejects`` with a local ``Callable[..., psycopg.Error]`` alias and
``db_state`` with ``DbState`` imported from ``tests/conftest.py`` under ``TYPE_CHECKING`` only.
"""

from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.infrastructure.config import Settings
from firm_payments.infrastructure.db import create_db_engine
from firm_payments.infrastructure.unit_of_work import SqlUnitOfWork

DbRejects = Callable[..., psycopg.Error]
"""Type of the ``db_rejects`` fixture: ``(conn, sql, params=None) -> psycopg.Error``."""
ServiceEngine = Callable[..., Engine]
"""Type of the ``service_engine`` fixture: ``(pool_size, url=None) -> Engine``."""


@pytest.fixture
def use_case(migrated_database: None, app_engine: Engine) -> MakeBulkPayment:
    """The use case on ``SqlUnitOfWork`` over the ``app`` engine (one transaction per call)."""
    return MakeBulkPayment(lambda: SqlUnitOfWork(app_engine))


def _rejects(conn: Connection, sql: str, params: dict[str, Any] | None = None) -> psycopg.Error:
    """Run ``sql`` in a savepoint, expect the database to reject it, return the driver error."""
    with pytest.raises(DBAPIError) as caught, conn.begin_nested():
        conn.execute(text(sql), params or {})
    error = caught.value.orig
    assert isinstance(error, psycopg.Error)
    return error


@pytest.fixture
def db_rejects() -> DbRejects:
    """``db_rejects(conn, sql, params=None)``: the statement fails; returns the driver error.

    The savepoint is rolled back, so the surrounding test transaction stays usable and the
    test can then prove that nothing was written.
    """
    return _rejects


@pytest.fixture
def service_engine(migrated_database: None, app_database_url: str) -> Iterator[ServiceEngine]:
    """``service_engine(pool_size, url=None)``: an engine built by ``create_db_engine`` exactly
    as the service builds it (pool, ``lock_timeout = 2s``, ``statement_timeout = 5s``), as the
    service account ``app`` unless ``url`` is given. Every engine is disposed after the test."""
    engines: list[Engine] = []

    def build(pool_size: int, url: str | None = None) -> Engine:
        settings = Settings(
            database_url=app_database_url if url is None else url,
            db_pool_size=pool_size,
            log_level="INFO",
        )
        engine = create_db_engine(settings)
        engines.append(engine)
        return engine

    yield build
    for engine in engines:
        engine.dispose()
