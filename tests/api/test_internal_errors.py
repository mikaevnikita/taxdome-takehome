"""Unexpected failures answer 500 with the stable error body and no internals (AC-15).

The HTTP application is built with ``build_http_app`` (the composition seam used by
``build_app``) around a ``MakeBulkPayment`` whose unit-of-work factory is a test double at the
port boundary:

- ``ExplodingUnitOfWork`` raises a non-database exception whose text looks like SQL and a path;
- ``FakeDriverErrorUnitOfWork`` raises a SQLAlchemy ``ProgrammingError`` carrying a statement,
  parameters and a driver message, as the driver would;
- ``CheckViolatingUnitOfWork`` wraps the real ``SqlUnitOfWork`` and, after the transfer was
  written, makes the real database reject an ``UPDATE`` (``CHECK (balance_cents >= 0)``).

Every case answers exactly ``{"error": {"code": "internal_error", "message": "Internal server
error."}}`` (api/openapi.yaml ``InternalError``) with ``application/json``: no ``details``, no
traceback, exception text, SQL or driver message. The exception is logged on the server. With
the real database nothing is committed and the key is not consumed: the same key then gets 201
from the normally wired service.

With the engine built as the service builds it (``create_db_engine``), a real constraint
violation is logged with its exception type and SQLSTATE only: no SQL parameters and no
failing-row text in any log record (``KeyCheckViolatingUnitOfWork`` makes the database reject a
statement whose parameters and failing row carry sentinels).

The unexpected exception is logged once and does not escape the application (``log_request``
answers the fixed 500 itself), so a default ``TestClient`` (``raise_server_exceptions=True``)
also receives the 500 response.
"""

import logging
from collections.abc import Callable, Iterator
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

# ``tests/api/conftest.py`` imports ``TestClient`` first (silencing Starlette's import-time
# warning there), so this import only reads the already loaded module.
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import ProgrammingError

from firm_payments.application.dto import BulkPaymentResult
from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.domain.firm import Firm
from firm_payments.domain.transfer import TransferPlan
from firm_payments.infrastructure.config import Settings
from firm_payments.infrastructure.db import create_db_engine
from firm_payments.infrastructure.repositories import (
    SqlFirmRepository,
    SqlIdempotencyRepository,
    SqlTransferRepository,
)
from firm_payments.infrastructure.unit_of_work import SqlUnitOfWork
from firm_payments.interface.routes import build_http_app
from firm_payments.interface.schemas import ErrorResponse
from firm_payments.main import LOG_FORMAT

if TYPE_CHECKING:
    from tests.api.conftest import Api, ClientFor, Post

INTERNAL_ERROR_BODY = {"error": {"code": "internal_error", "message": "Internal server error."}}
"""The exact 500 body of the contract (``components.responses.InternalError``)."""
EXCEPTION_TEXT = "SELECT secret_column FROM hidden_table WHERE token = 'Zq9Sentinel' /srv/app.py"
"""Exception text that must never reach the client."""
LEAKS = (
    "Zq9Sentinel",
    "secret_column",
    "hidden_table",
    "Traceback",
    'File "',
    "RuntimeError",
    "ProgrammingError",
    "IntegrityError",
    "CheckViolation",
    "sqlalchemy",
    "psycopg",
    "SELECT",
    "UPDATE",
    "INSERT",
    "balance_cents",
    "firms",
    "violates",
    "constraint",
    "sqlalche.me",
)
"""Fragments of tracebacks, exception text, SQL and driver messages."""
CreateFirms = Callable[..., tuple[Firm, ...]]


class InjectedFailure(RuntimeError):
    """A non-database failure injected by the test."""


# --- unit-of-work doubles at the port boundary ----------------------------------------------


class ExplodingUnitOfWork:
    """Fails as soon as the transaction would open, with SQL-looking exception text."""

    def __enter__(self) -> Self:
        raise InjectedFailure(EXCEPTION_TEXT)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None


class FakeDriverErrorUnitOfWork:
    """Fails like the driver would: a ``ProgrammingError`` with statement, params and message."""

    def __enter__(self) -> Self:
        raise ProgrammingError(
            "SELECT secret_column FROM hidden_table WHERE token = %(token)s",
            {"token": "Zq9Sentinel"},
            Exception('relation "hidden_table" does not exist'),
        )

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None


class CheckViolatingTransfers:
    """The real transfer repository; after a real ``add`` it sets a balance to -1 cent, which
    the real database rejects with a ``CHECK`` violation (an ``IntegrityError``)."""

    def __init__(self, real: SqlTransferRepository, firms: SqlFirmRepository) -> None:
        self._real = real
        self._firms = firms

    def add(self, plan: TransferPlan, idempotency_key: str) -> BulkPaymentResult:
        result = self._real.add(plan, idempotency_key)
        self._firms.set_balances(((plan.payer.id, -1),))
        return result


class CheckViolatingUnitOfWork:
    """A real ``SqlUnitOfWork`` whose transfer port triggers a real database error after the
    key was claimed and the bulk payment, payments, ledger entries and balances were written."""

    def __init__(self, engine: Engine) -> None:
        self._inner = SqlUnitOfWork(engine)

    @property
    def firms(self) -> SqlFirmRepository:
        return self._inner.firms

    @property
    def transfers(self) -> CheckViolatingTransfers:
        return CheckViolatingTransfers(self._inner.transfers, self._inner.firms)

    @property
    def idempotency(self) -> SqlIdempotencyRepository:
        return self._inner.idempotency

    def __enter__(self) -> Self:
        self._inner.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._inner.__exit__(exc_type, exc, traceback)

    def commit(self) -> None:
        self._inner.commit()


# --- helpers -------------------------------------------------------------------------------


def app_with(uow_factory: Callable[[], Any]) -> FastAPI:
    """The HTTP application around ``MakeBulkPayment(uow_factory)``."""
    return build_http_app(MakeBulkPayment(uow_factory), lambda: True, lambda: None)


def body_for(payer: str, payee: str) -> dict[str, Any]:
    """A valid request of $25.50 from ``payer`` to ``payee`` (uuid strings)."""
    return {
        "payer_firm_uuid": payer,
        "payments": [{"amount": "25.50", "payee_firm_uuid": payee, "description": "Fees"}],
    }


def assert_internal_error(response: httpx.Response) -> None:
    """Exactly the contract's 500 body; no internal detail anywhere in the response."""
    assert response.status_code == 500, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == INTERNAL_ERROR_BODY
    ErrorResponse.model_validate(response.json())
    for leak in LEAKS:
        assert leak not in response.text
        for name, value in response.headers.items():
            assert leak not in name
            assert leak not in value


@pytest.fixture
def app_engine_for_test(migrated_database: None, app_database_url: str) -> Iterator[Engine]:
    """An engine connected as the service account ``app`` for the failing unit of work."""
    engine = create_engine(app_database_url)
    yield engine
    engine.dispose()


# --- AC-15 without a database: forced internal error and forced driver error ---------------


@pytest.mark.timeout(30)
@pytest.mark.parametrize(
    "uow_factory",
    [
        pytest.param(ExplodingUnitOfWork, id="internal error"),
        pytest.param(FakeDriverErrorUnitOfWork, id="driver error"),
    ],
)
def test_unexpected_failure_gets_500_with_the_fixed_body_and_no_internals(
    uow_factory: Callable[[], Any], client_for: "ClientFor", post: "Post"
) -> None:
    """AC-15: any unexpected exception -> 500 ``internal_error`` with the fixed message, no
    ``details``, no traceback, exception text, SQL or driver message."""
    # Given a service whose storage fails unexpectedly
    with client_for(app_with(uow_factory)) as client:
        # When a valid request is sent
        response = post(client, body_for(str(uuid4()), str(uuid4())), str(uuid4()))

    # Then the client sees only the stable error body
    assert_internal_error(response)


@pytest.mark.timeout(30)
def test_unexpected_failure_is_logged_on_the_server_with_its_exception(
    caplog: pytest.LogCaptureFixture, client_for: "ClientFor", post: "Post"
) -> None:
    """The unknown exception goes to the server log only."""
    # Given a service whose storage fails with an injected failure
    caplog.set_level(logging.ERROR)
    with client_for(app_with(ExplodingUnitOfWork)) as client:
        # When a valid request is sent
        response = post(client, body_for(str(uuid4()), str(uuid4())), str(uuid4()))

    # Then the response is the fixed 500 and the log holds the exception itself
    assert response.status_code == 500
    logged = [
        record
        for record in caplog.records
        if record.levelno >= logging.ERROR
        and record.exc_info is not None
        and isinstance(record.exc_info[1], InjectedFailure)
    ]
    assert len(logged) == 1


@pytest.mark.timeout(30)
def test_unexpected_failure_does_not_escape_the_app_and_is_logged_once(
    caplog: pytest.LogCaptureFixture, post: "Post"
) -> None:
    """AC-15: an unexpected exception is logged exactly once (one ERROR-or-higher record in
    total, any logger, carrying the exception) and does not escape the application, so even a
    client that re-raises server exceptions gets the fixed 500 body."""
    # Given a service whose storage fails, and a client that raises server exceptions
    caplog.set_level(logging.ERROR)
    with TestClient(app_with(ExplodingUnitOfWork), raise_server_exceptions=True) as client:
        # When a valid request is sent
        response = post(client, body_for(str(uuid4()), str(uuid4())), str(uuid4()))

    # Then the client gets the fixed 500 body instead of the exception
    assert_internal_error(response)
    # And the exception is logged once in total
    errors = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert len(errors) == 1, [record.getMessage() for record in errors]
    assert errors[0].exc_info is not None
    assert isinstance(errors[0].exc_info[1], InjectedFailure)


@pytest.mark.timeout(30)
def test_400_still_wins_over_storage_failure_because_validation_runs_first(
    client_for: "ClientFor", post: "Post"
) -> None:
    """AC-15: validation happens before the transaction opens, so an invalid request gets 400
    even when storage is broken (storage is never reached)."""
    with client_for(app_with(ExplodingUnitOfWork)) as client:
        response = post(client, b"{not json", str(uuid4()))

    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "invalid_request"
    assert [detail["field"] for detail in response.json()["error"]["details"]] == ["body"]


# --- AC-15 with the real database: a real constraint error after partial writes -------------


@pytest.mark.integration
@pytest.mark.timeout(60)
def test_real_database_error_gets_500_without_sql_and_leaves_no_writes_and_the_key_free(
    create_firms: CreateFirms,
    app_engine_for_test: Engine,
    client_for: "ClientFor",
    post: "Post",
    api: "Api",
) -> None:
    """AC-15: a real ``CHECK`` violation inside the transaction -> 500 with the fixed body and
    no SQL or driver text; nothing is committed; the key is not consumed, so the same key then
    gets 201 from the normally wired service (``api``)."""
    # Given firms and a service whose transaction hits a real database error after writing
    payer, payee = create_firms(10_000, 0)
    body = body_for(str(payer.uuid), str(payee.uuid))
    key = api.new_key()
    before = api.db.table_counts()
    failing_app = app_with(lambda: CheckViolatingUnitOfWork(app_engine_for_test))

    # When a valid request is sent
    with client_for(failing_app) as client:
        response = post(client, body, key)

    # Then the client sees only the stable 500 body
    assert_internal_error(response)

    # And nothing was committed: no key, bulk payment, payment, ledger entry or balance change
    assert api.db.table_counts() == before
    assert api.db.balances(payer, payee) == [10_000, 0]

    # And the same key is processed normally by the correctly wired service
    retry = api.post(body, key)
    assert retry.status_code == 201, retry.text
    assert api.db.balances(payer, payee) == [7_450, 2_550]


# --- the 500 log of a real database error carries no request data ---------------------------

ROW_KEY_SENTINEL = "Zq9 row key sentinel"
"""A key that breaks ``CHECK (key ~ ...)``: it is both a bound parameter and failing-row text."""
ROW_HASH_SENTINEL = "Zq9RowHashSentinel"
"""Another bound parameter that the database repeats in the failing-row detail."""
DESCRIPTION_SENTINEL = "Zq9DescriptionSentinel"
"""A payment description of the request (written before the failure)."""
CHECK_VIOLATION_SQLSTATE = "23514"


class KeyCheckViolatingTransfers:
    """The real transfer repository; after a real ``add`` it claims a second key that breaks
    the key ``CHECK`` constraint, so the real database rejects the statement, quoting the row
    in its error detail."""

    def __init__(self, real: SqlTransferRepository, idempotency: SqlIdempotencyRepository) -> None:
        self._real = real
        self._idempotency = idempotency

    def add(self, plan: TransferPlan, idempotency_key: str) -> BulkPaymentResult:
        result = self._real.add(plan, idempotency_key)
        self._idempotency.claim(ROW_KEY_SENTINEL, ROW_HASH_SENTINEL)
        return result


class KeyCheckViolatingUnitOfWork(CheckViolatingUnitOfWork):
    """``CheckViolatingUnitOfWork`` whose failing statement carries the row sentinels."""

    @property
    def transfers(self) -> KeyCheckViolatingTransfers:  # type: ignore[override]
        return KeyCheckViolatingTransfers(self._inner.transfers, self._inner.idempotency)


@pytest.fixture
def service_like_engine(migrated_database: None, app_database_url: str) -> Iterator[Engine]:
    """An engine built by ``create_db_engine`` exactly as the service builds it (with
    ``hide_parameters``), as the service account ``app``; disposed afterwards."""
    engine = create_db_engine(
        Settings(database_url=app_database_url, db_pool_size=2, log_level="INFO")
    )
    yield engine
    engine.dispose()


@pytest.mark.integration
@pytest.mark.timeout(60)
def test_real_database_error_is_logged_with_its_type_and_sqlstate_but_no_request_data(
    create_firms: CreateFirms,
    service_like_engine: Engine,
    client_for: "ClientFor",
    post: "Post",
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A real constraint violation on the 500 path is logged once at ERROR with the exception
    type and the SQLSTATE (``23514``); no captured record (service records from DEBUG, others
    from WARNING), traceback included, carries the SQL parameters or the failing-row text (the
    bound key and hash) or the request's description; the ERROR record carries no firm uuid or
    idempotency key either."""
    # Given firms and a service whose transaction hits a real CHECK violation after writing
    payer, payee = create_firms(10_000, 0)
    key = f"fix2-{uuid4().hex}"
    body = body_for(str(payer.uuid), str(payee.uuid))
    body["payments"][0]["description"] = DESCRIPTION_SENTINEL
    app = app_with(lambda: KeyCheckViolatingUnitOfWork(service_like_engine))
    # (every service record from DEBUG up; other libraries from WARNING, as configured in
    # ``main.configure_logging``)
    caplog.set_level(logging.DEBUG, logger="firm_payments")

    # When a valid request is sent
    with client_for(app) as client:
        response = post(client, body, key)

    # Then the client gets the fixed 500
    assert_internal_error(response)
    # And exactly one ERROR record names the exception type and the SQLSTATE
    errors = [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert len(errors) == 1, [record.getMessage() for record in errors]
    error_text = rendered(errors[0])
    assert CHECK_VIOLATION_SQLSTATE in error_text, error_text
    assert "IntegrityError" in error_text or "CheckViolation" in error_text, error_text
    # And no record carries request data or failing-row text
    every_record = "\n".join(rendered(record) for record in caplog.records)
    for secret in (ROW_KEY_SENTINEL, ROW_HASH_SENTINEL, DESCRIPTION_SENTINEL):
        assert secret not in every_record, every_record
    for secret in (str(payer.uuid), str(payee.uuid), key):
        assert secret not in error_text, error_text


def rendered(record: logging.LogRecord) -> str:
    """``record`` as the service writes it (``LOG_FORMAT``), traceback and extras included."""
    text = logging.Formatter(LOG_FORMAT).format(record)
    return text + repr({name: value for name, value in vars(record).items() if name != "exc_info"})
