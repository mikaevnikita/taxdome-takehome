"""Shared fixtures of the black-box acceptance autotests (autotests/README.md).

The service is reached only through its public HTTP interface at ``BASE_URL`` (nginx, round robin
over two service instances). The API has no read endpoints, so balances, payments and
stored requests are read with read-only queries through ``AUTOTEST_DB_URL`` (role
``autotest_reader``, ``SELECT`` only). Nothing here imports the service's code.

Fixtures:
- ``api`` (``Api``): ``new_key``, ``post`` and the contract checks of the responses
  (``assert_result`` for 201, ``assert_error`` for 409 / 422, ``assert_invalid`` for 400);
- ``db`` (``Db``): the read-only state queries and the balance check of
  ``docs/architecture.md`` section 10.

Test modules cannot import each other (``--import-mode=importlib``), so helpers are fixtures;
modules import ``Api`` and ``Db`` for annotations only, under ``TYPE_CHECKING``.
"""

import json
import os
import re
import uuid
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, Final

import httpx
import psycopg
import pytest

ENDPOINT: Final = "/v1/bulk-payments"
JSON: Final = "application/json"
INVALID_MESSAGE: Final = "The request is invalid."

MESSAGES: Final[dict[str, str]] = {
    "insufficient_funds": (
        "The paying firm does not have enough funds for all payments in the request."
    ),
    "idempotency_key_conflict": "This Idempotency-Key was already used with a different request.",
}
"""The service's fixed message per error code used by the autotests (stable error body)."""

AMOUNT_OUT_RE: Final = re.compile(r"^(0|[1-9][0-9]*)\.[0-9]{2}$")
"""Contract ``AmountOut``."""


def _required_env(name: str) -> str:
    """Return the environment variable ``name`` or stop the run with a clear message."""
    value = os.environ.get(name, "").strip()
    if not value:
        pytest.fail(f"{name} is not set; run the autotests with `make autotest`", pytrace=False)
    return value


class Api:
    """The service's public HTTP interface plus the contract checks of its responses."""

    def __init__(self, client: httpx.Client) -> None:
        self.client = client

    @staticmethod
    def new_key() -> str:
        """A fresh idempotency key (a UUID fits the contract pattern), unique per run."""
        return str(uuid.uuid4())

    def post(self, body: Any, key: str | None) -> httpx.Response:
        """POST ``body`` as JSON with ``Idempotency-Key: key`` (header left out if ``None``)."""
        headers = {"Content-Type": JSON}
        if key is not None:
            headers["Idempotency-Key"] = key
        return self.client.post(ENDPOINT, content=json.dumps(body).encode(), headers=headers)

    @staticmethod
    def assert_result(
        response: httpx.Response,
        payer: str,
        payments: Sequence[tuple[str, str, str]],
        total: str,
    ) -> dict[str, Any]:
        """A 201 whose body is exactly the contract ``BulkPaymentResult``: ``payer``, ``total``
        and ``payments`` as ``(payee, amount, description)`` in request order, each with a
        distinct integer ``id``. Returns the body."""
        assert response.status_code == 201, response.text
        assert response.headers["content-type"] == JSON
        body: dict[str, Any] = response.json()
        assert set(body) == {"payer_firm_uuid", "total", "payments"}
        assert body["payer_firm_uuid"] == payer
        assert body["total"] == total
        assert AMOUNT_OUT_RE.fullmatch(total)
        for item in body["payments"]:
            assert set(item) == {"id", "payee_firm_uuid", "amount", "description"}
            assert isinstance(item["id"], int)
            assert not isinstance(item["id"], bool)
            assert AMOUNT_OUT_RE.fullmatch(item["amount"])
        ids = [item["id"] for item in body["payments"]]
        assert len(set(ids)) == len(ids)
        assert [
            (item["payee_firm_uuid"], item["amount"], item["description"])
            for item in body["payments"]
        ] == list(payments)
        return body

    @staticmethod
    def assert_error(response: httpx.Response, status: int, code: str) -> None:
        """Exactly the contract ``Error`` body without ``details``: ``status``, JSON, ``code``
        and its fixed message."""
        assert response.status_code == status, response.text
        assert response.headers["content-type"] == JSON
        assert response.json() == {"error": {"code": code, "message": MESSAGES[code]}}

    @staticmethod
    def assert_invalid(response: httpx.Response, field: str, issue: str) -> None:
        """Exactly a 400 ``invalid_request`` body with one detail ``(field, issue)``."""
        assert response.status_code == 400, response.text
        assert response.headers["content-type"] == JSON
        assert response.json() == {
            "error": {
                "code": "invalid_request",
                "message": INVALID_MESSAGE,
                "details": [{"field": field, "issue": issue}],
            }
        }


class Db:
    """Read-only queries on the service's database (role ``autotest_reader``, ``SELECT`` only).

    Used only for state the API does not expose (it has no read endpoints).
    """

    def __init__(self, conn: psycopg.Connection[tuple[Any, ...]]) -> None:
        self.conn = conn

    def _rows(self, sql: str, params: Mapping[str, Any]) -> list[tuple[Any, ...]]:
        return self.conn.execute(sql, params).fetchall()

    def balances(self, *firms: str) -> dict[str, int]:
        """Balances in cents of ``firms`` (uuid -> cents); every firm must exist."""
        rows = self._rows(
            "SELECT uuid::text, balance_cents FROM firms WHERE uuid = ANY(%(u)s::uuid[])",
            {"u": list(firms)},
        )
        result = {str(u): int(b) for u, b in rows}
        assert set(result) == set(firms), f"firms missing from the database: {firms}"
        return result

    def require_balances(self, expected: Mapping[str, int]) -> None:
        """Given step: the firms have exactly their fixture balances, else the run must restart."""
        actual = self.balances(*expected)
        if actual != dict(expected):
            pytest.fail(
                f"fixture firms are not at their starting balances ({actual} != "
                f"{dict(expected)}); start from a clean state with `make autotest-up`",
                pytrace=False,
            )

    def payments_of(self, payer: str) -> list[tuple[int, str, int, str]]:
        """Stored payments made by ``payer`` in id order:
        ``(id, payee uuid, cents, description)``."""
        rows = self._rows(
            "SELECT p.id, payee.uuid::text, p.amount_cents, p.description "
            "FROM payments p "
            "JOIN firms payer ON payer.id = p.payer_firm_id "
            "JOIN firms payee ON payee.id = p.payee_firm_id "
            "WHERE payer.uuid = %(u)s::uuid ORDER BY p.id",
            {"u": payer},
        )
        return [(int(i), str(u), int(c), str(d)) for i, u, c, d in rows]

    def linked_payments(self, payer: str, key: str) -> list[tuple[int, str, int, str]]:
        """Payments linked to the stored request of ``payer`` with ``key``, in id order:
        ``(id, payee uuid, cents, description)``."""
        rows = self._rows(
            "SELECT p.id, payee.uuid::text, p.amount_cents, p.description "
            "FROM payment_requests r "
            "JOIN firms payer ON payer.id = r.payer_firm_id "
            "JOIN payment_request_payments l ON l.payment_request_id = r.id "
            "JOIN payments p ON p.id = l.payment_id "
            "JOIN firms payee ON payee.id = p.payee_firm_id "
            "WHERE payer.uuid = %(u)s::uuid AND r.idempotency_key = %(k)s ORDER BY p.id",
            {"u": payer, "k": key},
        )
        return [(int(i), str(u), int(c), str(d)) for i, u, c, d in rows]

    def stored_requests(self, payer: str) -> list[tuple[str, int]]:
        """Requests stored for ``payer`` in id order: ``(idempotency key, status code)``."""
        rows = self._rows(
            "SELECT r.idempotency_key, r.status_code FROM payment_requests r "
            "JOIN firms f ON f.id = r.payer_firm_id "
            "WHERE f.uuid = %(u)s::uuid ORDER BY r.id",
            {"u": payer},
        )
        return [(str(k), int(s)) for k, s in rows]

    def assert_balance_check(self, start: Mapping[str, int]) -> None:
        """The balance check of ``docs/architecture.md`` section 10 for the firms of ``start``
        (uuid -> starting cents from ``autotests/fixtures.sql``): for every firm
        ``balance = start + received - paid`` over all ``payments``, no balance is negative, and
        the sum of their balances is unchanged. The fixture inserts no payments, so every
        payment counted here was made by the service."""
        rows = self._rows(
            "SELECT f.uuid::text, f.balance_cents, "
            "  (SELECT coalesce(sum(amount_cents), 0) FROM payments WHERE payee_firm_id = f.id), "
            "  (SELECT coalesce(sum(amount_cents), 0) FROM payments WHERE payer_firm_id = f.id) "
            "FROM firms f WHERE f.uuid = ANY(%(u)s::uuid[])",
            {"u": list(start)},
        )
        assert {str(r[0]) for r in rows} == set(start)
        for firm, balance, received, paid in rows:
            assert int(balance) == start[str(firm)] + int(received) - int(paid), firm
            assert int(balance) >= 0, firm
        assert sum(int(r[1]) for r in rows) == sum(start.values())


@pytest.fixture(scope="session")
def client() -> Iterator[httpx.Client]:
    """One HTTP client for the run, pointed at ``BASE_URL``; safe to share between threads."""
    with httpx.Client(
        base_url=_required_env("BASE_URL"),
        timeout=httpx.Timeout(30.0),
        limits=httpx.Limits(max_connections=100, max_keepalive_connections=100),
    ) as http_client:
        yield http_client


@pytest.fixture(scope="session")
def api(client: httpx.Client) -> Api:
    """Request helpers and contract checks of ``POST /v1/bulk-payments``."""
    return Api(client)


@pytest.fixture(scope="session")
def db() -> Iterator[Db]:
    """Read-only database access through ``AUTOTEST_DB_URL`` (``SELECT`` only)."""
    with psycopg.connect(_required_env("AUTOTEST_DB_URL"), autocommit=True) as conn:
        yield Db(conn)
