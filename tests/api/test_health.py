"""``GET /health`` and the Uvicorn factory (AC-16; api/openapi.yaml ``health``).

- database reachable -> 200 ``{"status": "ok"}`` (contract ``Health``);
- database not reachable -> 503 ``{"error": {"code": "service_busy", "message": "The database
  is not reachable."}}`` (contract ``Error``, example of the 503 response);
- every pooled connection taken for the whole pool timeout -> the same 503 body, no ERROR log
  record, and 200 again once a connection is free (real ``check_database`` on an engine built by
  ``create_db_engine`` with a pool of one);
- ``create_app`` with ``DATABASE_URL`` set builds a service whose health check reaches the real
  test database (the refusal without ``DATABASE_URL`` is in ``tests/unit/test_settings.py``).

``check_database`` itself is tested against the real database in
``tests/integration/test_check_database.py``; here it is a callable passed to ``build_http_app``.
"""

import logging
from collections.abc import Callable, Iterator
from functools import partial
from typing import TYPE_CHECKING, Any

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine

from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.infrastructure.config import Settings
from firm_payments.infrastructure.db import check_database, create_db_engine
from firm_payments.interface.routes import build_http_app
from firm_payments.interface.schemas import ErrorResponse, HealthResponse
from firm_payments.main import create_app

if TYPE_CHECKING:
    from tests.api.conftest import ClientFor

UNREACHABLE_BODY = {"error": {"code": "service_busy", "message": "The database is not reachable."}}


def never_used_unit_of_work() -> None:
    """The health check never opens a unit of work."""
    raise AssertionError("GET /health must not run the use case")


def app_with(uow_factory: "Callable[[], Any]", database_reachable: bool = True) -> FastAPI:
    """The HTTP application around ``MakeBulkPayment(uow_factory)``; ``GET /health`` reports
    ``database_reachable``."""
    return build_http_app(MakeBulkPayment(uow_factory), lambda: database_reachable, lambda: None)


@pytest.mark.timeout(30)
def test_health_answers_200_ok_when_the_database_is_reachable(client_for: "ClientFor") -> None:
    """Contract ``health`` 200: exactly ``{"status": "ok"}`` as JSON."""
    app = app_with(never_used_unit_of_work)

    with client_for(app) as client:
        response = client.get("/health")

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"status": "ok"}
    HealthResponse.model_validate(response.json())


@pytest.mark.timeout(30)
def test_health_answers_503_service_busy_when_the_database_is_not_reachable(
    client_for: "ClientFor",
) -> None:
    """Contract ``health`` 503: exactly the contract ``Error`` body, no ``details``, and no
    ``Retry-After`` header."""
    app = app_with(never_used_unit_of_work, database_reachable=False)

    with client_for(app) as client:
        response = client.get("/health")

    assert response.status_code == 503, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == UNREACHABLE_BODY
    assert "retry-after" not in response.headers
    ErrorResponse.model_validate(response.json())


@pytest.fixture
def restored_logging() -> Iterator[None]:
    """``create_app`` configures logging; restore the ``firm_payments`` and root loggers."""
    loggers = [logging.getLogger("firm_payments"), logging.getLogger()]
    saved = [(lg, list(lg.handlers), lg.level, lg.propagate) for lg in loggers]
    yield
    for lg, handlers, level, propagate in saved:
        for handler in lg.handlers:
            if handler not in handlers:
                lg.removeHandler(handler)
        for handler in handlers:
            if handler not in lg.handlers:
                lg.addHandler(handler)
        lg.setLevel(level)
        lg.propagate = propagate


@pytest.mark.integration
@pytest.mark.timeout(30)
def test_service_built_from_the_environment_reaches_the_database(
    migrated_database: None,
    app_database_url: str,
    restored_logging: None,
    monkeypatch: pytest.MonkeyPatch,
    client_for: "ClientFor",
) -> None:
    """AC-16: ``create_app`` reads ``DATABASE_URL`` (and the optional settings) from the
    environment and wires the real database check: ``GET /health`` -> 200."""
    # Given the environment of a correctly configured instance
    monkeypatch.setenv("DATABASE_URL", app_database_url)
    monkeypatch.setenv("DB_POOL_SIZE", "2")
    monkeypatch.setenv("LOG_LEVEL", "INFO")

    # When the Uvicorn factory builds the service and its health is asked
    with client_for(create_app()) as client:
        response = client.get("/health")

    # Then the database is reached
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ok"}


@pytest.fixture
def one_connection_engine(migrated_database: None, app_database_url: str) -> Iterator[Engine]:
    """An engine built by ``create_db_engine`` exactly as the service builds it, with a pool of
    one connection (pool timeout 2 s), as the service account ``app``; disposed afterwards."""
    engine = create_db_engine(
        Settings(database_url=app_database_url, db_pool_size=1, log_level="INFO")
    )
    yield engine
    engine.dispose()


@pytest.mark.integration
@pytest.mark.timeout(30)
def test_health_answers_503_without_an_error_log_when_no_pooled_connection_frees_up(
    one_connection_engine: Engine,
    client_for: "ClientFor",
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When every pooled connection stays taken for the whole pool timeout, ``GET /health`` with
    the real ``check_database`` answers exactly the contract 503 ``service_busy`` body (not 500
    ``internal_error``), and nothing is logged at ERROR (no traceback); once the connection is
    free again it answers 200."""
    # Given a service whose only pooled connection is held by someone else
    caplog.set_level(logging.INFO)
    uow_factory: Callable[[], Any] = never_used_unit_of_work
    app = build_http_app(
        MakeBulkPayment(uow_factory),
        partial(check_database, one_connection_engine),
        lambda: None,
    )
    with client_for(app) as client:
        with one_connection_engine.connect():
            # When the health is asked while it stays taken
            busy = client.get("/health")

        # And again after it was returned to the pool
        free = client.get("/health")

    # Then the busy answer is the contract 503, without Retry-After
    assert busy.status_code == 503, busy.text
    assert busy.headers["content-type"] == "application/json"
    assert busy.json() == UNREACHABLE_BODY
    assert "retry-after" not in busy.headers
    # And nothing was logged as an error
    errors = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert errors == [], [record.getMessage() for record in errors]
    # And the service recovers by itself
    assert free.status_code == 200, free.text
    assert free.json() == {"status": "ok"}
