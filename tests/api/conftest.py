"""Fixtures of the API tests (``POST /v1/bulk-payments`` through FastAPI's ``TestClient``).

- ``client``: the service exactly as ``main.build_app`` wires it, on the real test database
  (service account ``app``), lifespan running; server exceptions propagate into the test;
- ``client_for(app)``: a ``TestClient`` around any application (``build_http_app`` with test
  doubles at the port boundary) that returns a 500 as a response instead of raising;
- ``post(client, body, key)``: the POST helper.

Starlette warns once, at import, that its ``TestClient`` prefers another HTTP client than the
approved ``httpx``. Only that warning, only during this import, is ignored; any other warning
still fails the run.
"""

import json
import warnings
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from starlette.exceptions import StarletteDeprecationWarning

from firm_payments.infrastructure.config import Settings
from firm_payments.main import build_app

with warnings.catch_warnings():
    warnings.simplefilter("ignore", StarletteDeprecationWarning)
    from fastapi.testclient import TestClient

ENDPOINT = "/v1/bulk-payments"

ClientFor = Callable[[FastAPI], TestClient]
"""``client_for(app)``: a ``TestClient`` with ``raise_server_exceptions=False``."""
Post = Callable[[TestClient, "dict[str, Any] | bytes", "str | None"], httpx.Response]
"""``post(client, body, key)``: ``body`` a dict sent as JSON or raw bytes; ``key`` ``None``
sends no ``Idempotency-Key``."""


def _post(client: TestClient, body: dict[str, Any] | bytes, key: str | None) -> httpx.Response:
    """POST ``body`` as ``application/json`` with ``key`` in ``Idempotency-Key`` (if any)."""
    headers = {"Content-Type": "application/json"}
    if key is not None:
        headers["Idempotency-Key"] = key
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    response: httpx.Response = client.post(ENDPOINT, content=content, headers=headers)
    return response


@pytest.fixture
def client(migrated_database: None, app_database_url: str) -> Iterator[TestClient]:
    """The service as wired by ``build_app`` on the test database, lifespan running."""
    settings = Settings(database_url=app_database_url, db_pool_size=2, log_level="INFO")
    with TestClient(build_app(settings)) as test_client:
        yield test_client


@pytest.fixture
def client_for() -> ClientFor:
    """``client_for(app)``: a ``TestClient`` reading 500 responses instead of raising.

    Use it as a context manager so the app's lifespan runs.
    """

    def build(app: FastAPI) -> TestClient:
        return TestClient(app, raise_server_exceptions=False)

    return build


@pytest.fixture
def post() -> Post:
    """``post(client, body, key)`` for any client."""
    return _post
