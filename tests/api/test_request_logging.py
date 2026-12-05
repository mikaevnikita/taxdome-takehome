"""One outcome log line per request, never the body.

The ``log_request`` middleware writes exactly one INFO record per request on the logger
``firm_payments.requests`` with the attributes ``method``, ``path`` (no query string),
``status`` (int), ``duration_ms`` (float), ``idempotency_key`` (the header only when it matches
the contract pattern, else ``None``) and ``bulk_payment_id`` (the id of an accepted or replayed
201, else ``None``); the values are also in the message. The request body and other headers
are never logged. An exception escaping the route is logged with status 500. In the message
the path is written as Python ``repr`` (quoted and escaped), so URL text cannot forge fields or
lines.

Records are captured with ``caplog``; the accepted, replayed and denied cases run on the real
test database (``api``), the others on ``build_http_app`` with doubles at the port boundary.
"""

import logging
from collections.abc import Callable
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self
from uuid import uuid4

import pytest
from fastapi import FastAPI

from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.domain.firm import Firm
from firm_payments.interface.routes import REQUEST_LOGGER_NAME, build_http_app

if TYPE_CHECKING:
    from collections.abc import Callable

    from tests.api.conftest import Api, ClientFor, Post

    CreateFirms = Callable[..., tuple[Firm, ...]]

BODY_SENTINEL = "Zq9BodySentinel"
"""Text placed in the request body; it must never reach the log."""
HEADER_SENTINEL = "Zq9HeaderSentinel"
"""Text placed in an ``Authorization`` header; it must never reach the log."""
LOGGED_ATTRIBUTES = (
    "method",
    "path",
    "status",
    "duration_ms",
    "idempotency_key",
    "bulk_payment_id",
)


def the_request_record(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    """The one record of the request logger captured so far (fails unless exactly one)."""
    records = [record for record in caplog.records if record.name == REQUEST_LOGGER_NAME]
    assert len(records) == 1, [record.getMessage() for record in records]
    return records[0]


def logged(record: logging.LogRecord) -> dict[str, object]:
    """The request attributes of ``record`` except the measured duration."""
    return {name: getattr(record, name) for name in LOGGED_ATTRIBUTES if name != "duration_ms"}


def assert_no_sentinel(record: logging.LogRecord) -> None:
    """Neither the body nor the ``Authorization`` header reached the record."""
    everything = record.getMessage() + repr(vars(record))
    assert BODY_SENTINEL not in everything
    assert HEADER_SENTINEL not in everything


class ExplodingUnitOfWork:
    """Fails as soon as the transaction would open."""

    def __enter__(self) -> Self:
        raise RuntimeError("injected failure")

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None


def app_with(uow_factory: "Callable[[], Any]") -> FastAPI:
    """The HTTP application around ``MakeBulkPayment(uow_factory)``; the database counts as
    reachable for ``GET /health``."""
    return build_http_app(MakeBulkPayment(uow_factory), lambda: True, lambda: None)


@pytest.fixture
def request_log(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    """``caplog`` capturing the request logger at INFO."""
    caplog.set_level(logging.INFO, logger=REQUEST_LOGGER_NAME)
    return caplog


@pytest.mark.integration
@pytest.mark.timeout(60)
def test_accepted_request_logs_one_line_with_its_key_and_bulk_payment_id_but_no_body(
    create_firms: "CreateFirms", api: "Api", request_log: pytest.LogCaptureFixture
) -> None:
    """A 201 -> exactly one INFO record with method, path, status 201, a duration, the key and
    the new bulk payment id; the body and other headers are not logged."""
    # Given firms and a request whose description and Authorization header are sentinels
    payer, payee = create_firms(10_000, 0)
    key = api.new_key()
    body = api.body(payer, ("10.00", payee, BODY_SENTINEL))
    request_log.clear()

    # When it is accepted
    response = api.client.post(
        "/v1/bulk-payments",
        json=body,
        headers={"Idempotency-Key": key, "Authorization": f"Bearer {HEADER_SENTINEL}"},
    )
    assert response.status_code == 201, response.text
    bulk_payment_id = response.json()["bulk_payment_id"]

    # Then one record describes the outcome
    record = the_request_record(request_log)
    assert record.levelno == logging.INFO
    assert logged(record) == {
        "method": "POST",
        "path": "/v1/bulk-payments",
        "status": 201,
        "idempotency_key": key,
        "bulk_payment_id": bulk_payment_id,
    }
    duration = getattr(record, "duration_ms")  # noqa: B009
    assert isinstance(duration, float)
    assert duration >= 0
    # And the values are in the message, the body and the Authorization header are not
    message = record.getMessage()
    for value in ("POST", "/v1/bulk-payments", "201", key, bulk_payment_id):
        assert value in message
    assert_no_sentinel(record)


@pytest.mark.integration
@pytest.mark.timeout(60)
def test_replayed_201_logs_the_original_bulk_payment_id(
    create_firms: "CreateFirms", api: "Api", request_log: pytest.LogCaptureFixture
) -> None:
    """AC-14: a replayed 201 is logged with the id of the bulk payment it replays."""
    # Given an accepted request
    payer, payee = create_firms(10_000, 0)
    key = api.new_key()
    body = api.body(payer, ("10.00", payee, "Fees"))
    first = api.post(body, key)
    assert first.status_code == 201, first.text
    request_log.clear()

    # When it is sent again with the same key
    assert api.post(body, key).status_code == 201

    # Then the replay is logged with the original id
    record = the_request_record(request_log)
    assert logged(record) == {
        "method": "POST",
        "path": "/v1/bulk-payments",
        "status": 201,
        "idempotency_key": key,
        "bulk_payment_id": first.json()["bulk_payment_id"],
    }


@pytest.mark.integration
@pytest.mark.timeout(60)
def test_denied_request_logs_its_key_and_no_bulk_payment_id(
    create_firms: "CreateFirms", api: "Api", request_log: pytest.LogCaptureFixture
) -> None:
    """A 422 -> status 422, the key, ``bulk_payment_id`` ``None``; no body."""
    payer, payee = create_firms(100, 0)
    key = api.new_key()
    request_log.clear()

    response = api.post(api.body(payer, ("1.01", payee, BODY_SENTINEL)), key)

    assert response.status_code == 422, response.text
    record = the_request_record(request_log)
    assert logged(record) == {
        "method": "POST",
        "path": "/v1/bulk-payments",
        "status": 422,
        "idempotency_key": key,
        "bulk_payment_id": None,
    }
    assert_no_sentinel(record)


@pytest.mark.timeout(30)
def test_malformed_idempotency_key_is_not_logged(
    client_for: "ClientFor", post: "Post", request_log: pytest.LogCaptureFixture
) -> None:
    """A key outside the contract pattern -> 400 logged with key ``None``; the untrusted header
    text never reaches the log."""
    app = app_with(ExplodingUnitOfWork)
    malformed = f"{HEADER_SENTINEL} with spaces"

    with client_for(app) as client:
        response = post(client, {"payer_firm_uuid": BODY_SENTINEL}, malformed)

    assert response.status_code == 400, response.text
    record = the_request_record(request_log)
    assert logged(record) == {
        "method": "POST",
        "path": "/v1/bulk-payments",
        "status": 400,
        "idempotency_key": None,
        "bulk_payment_id": None,
    }
    assert_no_sentinel(record)


@pytest.mark.timeout(30)
def test_logged_path_has_no_query_string(
    client_for: "ClientFor", request_log: pytest.LogCaptureFixture
) -> None:
    """``GET /health?probe=...`` is logged as path ``/health`` without the query."""
    app = app_with(ExplodingUnitOfWork)

    with client_for(app) as client:
        response = client.get(f"/health?probe={HEADER_SENTINEL}")

    assert response.status_code == 200, response.text
    record = the_request_record(request_log)
    assert logged(record) == {
        "method": "GET",
        "path": "/health",
        "status": 200,
        "idempotency_key": None,
        "bulk_payment_id": None,
    }
    assert_no_sentinel(record)


@pytest.mark.timeout(30)
def test_request_that_fails_unexpectedly_is_logged_with_status_500(
    client_for: "ClientFor", post: "Post", request_log: pytest.LogCaptureFixture
) -> None:
    """AC-15: an exception escaping the route -> one record with status 500, the key and no
    bulk payment id."""
    app = app_with(ExplodingUnitOfWork)
    key = str(uuid4())
    body = {
        "payer_firm_uuid": str(uuid4()),
        "payments": [{"amount": "1.00", "payee_firm_uuid": str(uuid4()), "description": "Fee"}],
    }

    with client_for(app) as client:
        response = post(client, body, key)

    assert response.status_code == 500, response.text
    record = the_request_record(request_log)
    assert logged(record) == {
        "method": "POST",
        "path": "/v1/bulk-payments",
        "status": 500,
        "idempotency_key": key,
        "bulk_payment_id": None,
    }


@pytest.mark.timeout(30)
@pytest.mark.parametrize(
    ("url", "path"),
    [
        pytest.param("/nope", "/nope", id="plain path"),
        pytest.param(
            "/x%20200%201.0ms%20idempotency_key=forged%20bulk_payment_id=forged",
            "/x 200 1.0ms idempotency_key=forged bulk_payment_id=forged",
            id="spaces and key=value text",
        ),
        pytest.param(
            "/x%0AGET%20/v1/bulk-payments%20201%0D%1B[2J",
            "/x\nGET /v1/bulk-payments 201\r\x1b[2J",
            id="newline, carriage return and escape",
        ),
        pytest.param("/x'%22", "/x'\"", id="single and double quotes"),
    ],
)
def test_logged_path_is_quoted_and_escaped_so_it_cannot_forge_fields(
    url: str, path: str, client_for: "ClientFor", request_log: pytest.LogCaptureFixture
) -> None:
    """The path in the log line is written as Python ``repr`` (quoted, control characters and
    quotes escaped), so text in a URL can neither add fields such as ``idempotency_key=...`` nor
    start a new log line."""
    # Given a request to an unknown path whose decoded text imitates log fields or lines
    app = app_with(ExplodingUnitOfWork)

    # When it is answered (404)
    with client_for(app) as client:
        response = client.get(url)

    # Then the message starts with the quoted, escaped path and ends with the real fields
    assert response.status_code == 404, response.text
    message = the_request_record(request_log).getMessage()
    assert message.startswith(f"GET {path!r} 404 "), message
    assert message.endswith("ms idempotency_key=None bulk_payment_id=None"), message
    assert "\n" not in message
    assert "\r" not in message
    assert "\x1b" not in message
