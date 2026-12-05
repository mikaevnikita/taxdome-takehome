"""Fixtures of the integration tests: the use case on ``SqlUnitOfWork`` over the test database.

``service_instance(pool_size)`` builds one service instance exactly as ``main.build_app`` wires
it: ``MakeBulkPayment`` over ``SqlUnitOfWork`` on an engine from ``create_db_engine`` (the
service's pool and per-connection lock and statement timeouts) as the service account ``app``.
Each instance has its own engine, so several instances share nothing but the database. Engines
are disposed after the test.
"""

from collections.abc import Callable, Iterator
from functools import partial

import pytest
from sqlalchemy import Engine

from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.infrastructure.config import Settings
from firm_payments.infrastructure.db import create_db_engine
from firm_payments.infrastructure.unit_of_work import SqlUnitOfWork

ServiceEngine = Callable[[int], Engine]
"""Type of the ``service_engine`` fixture: ``(pool_size) -> Engine``."""
ServiceInstance = Callable[[int], MakeBulkPayment]
"""Type of the ``service_instance`` fixture: ``(pool_size) -> MakeBulkPayment``."""


@pytest.fixture
def service_engine(migrated_database: None, app_database_url: str) -> Iterator[ServiceEngine]:
    """``service_engine(pool_size)``: an engine as the service builds it, as ``app``."""
    engines: list[Engine] = []

    def build(pool_size: int) -> Engine:
        settings = Settings(database_url=app_database_url, db_pool_size=pool_size, log_level="INFO")
        engine = create_db_engine(settings)
        engines.append(engine)
        return engine

    yield build
    for engine in engines:
        engine.dispose()


@pytest.fixture
def service_instance(service_engine: ServiceEngine) -> ServiceInstance:
    """``service_instance(pool_size)``: one service instance with its own engine."""

    def build(pool_size: int) -> MakeBulkPayment:
        return MakeBulkPayment(partial(SqlUnitOfWork, service_engine(pool_size)))

    return build


@pytest.fixture
def use_case(service_instance: ServiceInstance) -> MakeBulkPayment:
    """One service instance with a pool of 2 connections."""
    return service_instance(2)
