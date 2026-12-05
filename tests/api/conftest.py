"""Fixtures shared by the API tests (``POST /v1/bulk-payments`` through FastAPI's ``TestClient``).

- ``api`` / ``tolerant_api``: an ``Api`` object around the service as wired by ``build_app`` on
  the real test database (service account ``app``), lifespan running. It bundles the request
  helpers (``new_key``, ``body``, ``post``), committed-state reads (``db``, a ``DbState``) and
  the shared contract checks (``assert_denied`` for 422, ``assert_invalid_request`` for 400).
  The tolerant one is created with ``raise_server_exceptions=False`` so a 500 is a response;
- ``client_for(app)`` and ``post(client, ...)``: a tolerant ``TestClient`` around any
  application (``build_http_app`` with test doubles at the port boundary) and the POST helper
  for it.

Test modules cannot import each other (``--import-mode=importlib``), so helpers are fixtures.
Modules import ``Api``, the aliases below and ``TestClient`` for annotations only, under
``TYPE_CHECKING``.

Starlette 1.x warns once, at import, that its ``TestClient`` prefers ``httpx2`` over the
approved ``httpx``. Only that warning, only during this import, is ignored; any other warning
still fails the run.
"""

import json
import warnings
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from starlette.exceptions import StarletteDeprecationWarning

from firm_payments.domain.firm import Firm
from firm_payments.infrastructure.config import Settings
from firm_payments.interface.schemas import ErrorResponse
from firm_payments.main import build_app

if TYPE_CHECKING:
    from tests.conftest import DbState

with warnings.catch_warnings():
    warnings.simplefilter("ignore", StarletteDeprecationWarning)
    from fastapi.testclient import TestClient

ENDPOINT = "/v1/bulk-payments"
JSON = "application/json"
INVALID_MESSAGE = "The request is invalid."
DENIAL_BODIES: dict[str, dict[str, dict[str, str]]] = {
    "unknown_firm": {
        "error": {
            "code": "unknown_firm",
            "message": "The paying firm or a receiving firm does not exist.",
        }
    },
    "self_payment": {"error": {"code": "self_payment", "message": "A firm cannot pay itself."}},
    "insufficient_funds": {
        "error": {
            "code": "insufficient_funds",
            "message": (
                "The paying firm does not have enough funds for all payments in the request."
            ),
        }
    },
    "balance_limit_exceeded": {
        "error": {
            "code": "balance_limit_exceeded",
            "message": "A receiving firm's balance would exceed the allowed limit.",
        }
    },
}
"""The exact 422 bodies per denial code (contract ``Error`` without ``details``)."""

ClientFor = Callable[[FastAPI], TestClient]
"""``client_for(app)``: a ``TestClient`` with ``raise_server_exceptions=False``."""
Post = Callable[..., httpx.Response]
"""``post(client, body: dict | bytes, key: str | bytes | None, content_type=JSON)``."""


def _service(app_database_url: str) -> FastAPI:
    """The application exactly as the composition root wires it, on the test database."""
    return build_app(Settings(database_url=app_database_url, db_pool_size=2, log_level="INFO"))


def _post(
    client: TestClient,
    body: dict[str, Any] | bytes,
    key: str | bytes | None,
    content_type: str | None = JSON,
) -> httpx.Response:
    """POST ``body`` (a dict sent as JSON, or raw bytes) to the endpoint.

    ``key`` goes into ``Idempotency-Key`` (omitted when ``None``; ``bytes`` are sent as raw
    header bytes for non-ASCII input). ``content_type`` ``None`` sends no ``Content-Type``.
    """
    headers: dict[bytes, bytes] = {}
    if content_type is not None:
        headers[b"Content-Type"] = content_type.encode("ascii")
    if key is not None:
        headers[b"Idempotency-Key"] = key if isinstance(key, bytes) else key.encode("ascii")
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    response: httpx.Response = client.post(ENDPOINT, content=content, headers=headers)
    return response


def _uuid_of(firm: Firm | str) -> str:
    """The uuid string of ``firm`` (a ``Firm`` or already a uuid string)."""
    return str(firm.uuid) if isinstance(firm, Firm) else firm


class Api:
    """The running service plus the request helpers and contract checks the API tests share.

    ``client`` is the ``TestClient``; ``db`` reads committed database state (``DbState``).
    """

    def __init__(self, client: TestClient, db: "DbState") -> None:
        self.client = client
        self.db = db

    @staticmethod
    def new_key() -> str:
        """A fresh valid idempotency key (a UUID, as the contract suggests)."""
        return str(uuid4())

    def post(
        self,
        body: dict[str, Any] | bytes,
        key: str | bytes | None,
        content_type: str | None = JSON,
    ) -> httpx.Response:
        return _post(self.client, body, key, content_type)

    @staticmethod
    def body(payer: Firm | str, *payments: tuple[str, Firm | str, str]) -> dict[str, Any]:
        """A request body; ``payments`` are ``(amount, payee, description)``; firms or uuid
        strings."""
        return {
            "payer_firm_uuid": _uuid_of(payer),
            "payments": [
                {"amount": amount, "payee_firm_uuid": _uuid_of(payee), "description": text}
                for amount, payee, text in payments
            ],
        }

    def assert_denied(
        self,
        response: httpx.Response,
        code: str,
        key: str,
        before: dict[str, int],
        *,
        firms: tuple[Firm, ...],
    ) -> None:
        """The contract 422 for ``code``, and nothing written except the key.

        Status 422, ``application/json``, exactly ``DENIAL_BODIES[code]`` (``error.code`` and
        ``error.message`` only, a valid ``ErrorResponse``), no ``Retry-After`` (a denial is
        final for its key). ``firms`` keep the balances they were created with; the only new
        row anywhere (``before`` = ``db.table_counts()``) is the key, which stores this denial.
        """
        assert response.status_code == 422, response.text
        assert response.headers["content-type"] == "application/json"
        body = response.json()
        assert body == DENIAL_BODIES[code]
        ErrorResponse.model_validate(body)
        assert "retry-after" not in response.headers
        assert self.db.balances(*firms) == [firm.balance.cents for firm in firms]
        assert self.db.table_counts() == {
            **before,
            "idempotency_keys": before["idempotency_keys"] + 1,
        }
        [(_, outcome)] = self.db.stored_key(key)
        assert outcome["code"] == code
        assert outcome["message"] == DENIAL_BODIES[code]["error"]["message"]

    @staticmethod
    def assert_invalid_request(response: httpx.Response, expected_fields: list[str]) -> list[str]:
        """The exact contract 400 body naming ``expected_fields`` in order; returns the issues.

        Every detail has exactly ``field`` and a non-empty ``issue``; no traceback, library or
        exception name appears in the response.
        """
        assert response.status_code == 400, response.text
        assert response.headers["content-type"] == "application/json"
        body = response.json()
        assert set(body) == {"error"}
        assert set(body["error"]) == {"code", "message", "details"}
        assert body["error"]["code"] == "invalid_request"
        assert body["error"]["message"] == INVALID_MESSAGE
        details = body["error"]["details"]
        assert isinstance(details, list)
        for detail in details:
            assert set(detail) == {"field", "issue"}
            assert isinstance(detail["issue"], str)
            assert detail["issue"].strip()
        assert [detail["field"] for detail in details] == expected_fields
        ErrorResponse.model_validate(body)
        for leak in ("Traceback", "pydantic", "ValidationError", "InvalidAmount", 'File "'):
            assert leak not in response.text
        return [str(detail["issue"]) for detail in details]


@pytest.fixture
def api(migrated_database: None, app_database_url: str, db_state: "DbState") -> Iterator[Api]:
    """The service as wired by ``build_app`` on the test database, lifespan running; server
    exceptions propagate into the test.

    Leaving the ``TestClient`` block shuts the app down; the app must then release its
    connection pool (pytest turns unclosed psycopg connections into errors).
    """
    with TestClient(_service(app_database_url)) as client:
        yield Api(client, db_state)


@pytest.fixture
def tolerant_api(
    migrated_database: None, app_database_url: str, db_state: "DbState"
) -> Iterator[Api]:
    """Like ``api``, but a server error is returned as a 500 response instead of raised."""
    with TestClient(_service(app_database_url), raise_server_exceptions=False) as client:
        yield Api(client, db_state)


@pytest.fixture
def client_for() -> ClientFor:
    """``client_for(app)``: a ``TestClient`` reading 500 responses instead of raising.

    Starlette re-raises an exception after the catch-all handler produced the response, so
    ``raise_server_exceptions=False`` is needed to read that response. Use it as a context
    manager so the app's lifespan runs.
    """

    def build(app: FastAPI) -> TestClient:
        return TestClient(app, raise_server_exceptions=False)

    return build


@pytest.fixture
def post() -> Post:
    """``post(client, body, key, content_type="application/json")`` for any client."""
    return _post
