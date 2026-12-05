"""Shared fixtures of the black-box acceptance autotests (autotests/README.md).

The service is reached only through its public HTTP interface at ``BASE_URL`` (nginx in front
of two service instances). The API exposes no read endpoints (PRD Q-9), so balances, payments,
ledger entries and stored idempotency keys are read with read-only queries through
``AUTOTEST_DB_URL`` (role ``autotest_reader``, ``SELECT`` only). Nothing here imports the
service's code.

Fixtures:
- ``api`` (``Api``): request helpers (``new_key``, ``payment``, ``body``, ``post``,
  ``post_raw``) and the contract checks (``assert_result`` for 201, ``assert_error`` for 409 /
  422 / 503, ``assert_invalid`` for 400, ``assert_no_internals``);
- ``db`` (``Db``): the read-only state queries (balances, snapshots of firms, payments, ledger,
  stored keys, reconciliation).

Test modules cannot import each other (``--import-mode=importlib``), so helpers are fixtures;
modules import ``Api`` and ``Db`` for annotations only, under ``TYPE_CHECKING``.
"""

import json
import os
import re
import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import httpx
import psycopg
import pytest

ENDPOINT: Final = "/v1/bulk-payments"
JSON: Final = "application/json"

INVALID_MESSAGE: Final = "The request is invalid."

MESSAGES: Final[dict[str, str]] = {
    "unknown_firm": "The paying firm or a receiving firm does not exist.",
    "self_payment": "A firm cannot pay itself.",
    "insufficient_funds": (
        "The paying firm does not have enough funds for all payments in the request."
    ),
    "balance_limit_exceeded": "A receiving firm's balance would exceed the allowed limit.",
    "idempotency_key_conflict": "This Idempotency-Key was already used with a different request.",
    "service_busy": "The service is busy. Retry the request with the same Idempotency-Key.",
    "not_found": "The requested resource was not found.",
    "method_not_allowed": "The method is not allowed for this resource.",
}
"""The service's fixed message per error code (stable error body, FR-11)."""

INTERNAL_MARKERS: Final = (
    "Traceback",
    'File "',
    "psycopg",
    "sqlalchemy",
    "pydantic",
    "SQLSTATE",
    "SELECT ",
    "INSERT INTO",
    "UPDATE ",
    "firm_payments",
)
"""Fragments that would reveal internals (stack traces, SQL, driver or library messages)."""

UUID_RE: Final = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
AMOUNT_OUT_RE: Final = re.compile(r"^(0|[1-9][0-9]*)\.[0-9]{2}$")


def _required_env(name: str) -> str:
    """Return the environment variable ``name`` or stop the run with a clear message."""
    value = os.environ.get(name, "").strip()
    if not value:
        pytest.fail(f"{name} is not set; run the autotests with `make autotest`", pytrace=False)
    return value


@dataclass(frozen=True)
class FirmsState:
    """What a request could change for a set of firms: their balances (uuid -> cents) and the
    number of payments, ledger entries and bulk payments that involve them."""

    balances: tuple[tuple[str, int], ...]
    payments: int
    ledger_entries: int
    bulk_payments: int


class Api:
    """The service's public HTTP interface plus the contract checks of its responses."""

    def __init__(self, client: httpx.Client) -> None:
        self.client = client

    @staticmethod
    def new_key() -> str:
        """A fresh idempotency key (a UUID fits the contract pattern), unique per run."""
        return str(uuid.uuid4())

    @staticmethod
    def payment(amount: Any, payee: str, description: str = "Autotest payment") -> dict[str, Any]:
        """One item of ``payments``; ``amount`` may be any JSON value (for invalid cases)."""
        return {"amount": amount, "payee_firm_uuid": payee, "description": description}

    @staticmethod
    def body(payer: str, payments: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """A ``BulkPaymentRequest`` body."""
        return {"payer_firm_uuid": payer, "payments": list(payments)}

    def post(self, body: Any, key: str | None) -> httpx.Response:
        """POST ``body`` as JSON with ``Idempotency-Key: key`` (header left out if ``None``)."""
        headers = {"Content-Type": JSON}
        if key is not None:
            headers["Idempotency-Key"] = key
        return self.client.post(ENDPOINT, content=json.dumps(body).encode(), headers=headers)

    def post_raw(
        self, content: bytes, headers: Mapping[str, str | bytes], path: str = ENDPOINT
    ) -> httpx.Response:
        """POST raw bytes with exactly the given headers (malformed bodies and headers)."""
        return self.client.post(path, content=content, headers=dict(headers))

    @staticmethod
    def assert_no_internals(response: httpx.Response) -> None:
        """The body reveals no stack trace, SQL, driver or library message (FR-11, AC-15)."""
        for marker in INTERNAL_MARKERS:
            assert marker not in response.text, f"response reveals {marker!r}: {response.text}"

    def assert_error(
        self, response: httpx.Response, status: int, code: str, message: str | None = None
    ) -> None:
        """Exactly the contract ``Error`` body without ``details``: ``status``, JSON, ``code``
        and its fixed message (``MESSAGES[code]`` unless ``message`` is given)."""
        assert response.status_code == status, response.text
        assert response.headers["content-type"] == JSON
        assert response.json() == {"error": {"code": code, "message": message or MESSAGES[code]}}
        self.assert_no_internals(response)

    def assert_invalid(
        self, response: httpx.Response, field: str, issue: str | None = None
    ) -> None:
        """A 400 ``invalid_request`` with the fixed message and exactly one detail naming
        ``field``; its issue is ``issue`` if given, else a non-empty text."""
        assert response.status_code == 400, response.text
        assert response.headers["content-type"] == JSON
        body = response.json()
        assert set(body) == {"error"}
        assert set(body["error"]) == {"code", "message", "details"}
        assert body["error"]["code"] == "invalid_request"
        assert body["error"]["message"] == INVALID_MESSAGE
        details = body["error"]["details"]
        assert len(details) == 1, details
        assert set(details[0]) == {"field", "issue"}
        assert details[0]["field"] == field
        assert isinstance(details[0]["issue"], str)
        assert details[0]["issue"]
        if issue is not None:
            assert details[0]["issue"] == issue
        self.assert_no_internals(response)

    @staticmethod
    def assert_result(
        response: httpx.Response,
        payer: str,
        payments: Sequence[tuple[str, str, str]],
        total: str,
    ) -> dict[str, Any]:
        """A 201 whose body is exactly the contract ``BulkPaymentResult``: ``payer``, ``total``
        and ``payments`` as ``(payee, amount, description)`` in request order; ids are distinct
        integers, ``bulk_payment_id`` a UUID, ``created_at`` a date-time with a time zone.
        Returns the body."""
        assert response.status_code == 201, response.text
        assert response.headers["content-type"] == JSON
        body: dict[str, Any] = response.json()
        assert set(body) == {
            "bulk_payment_id",
            "payer_firm_uuid",
            "total",
            "payments",
            "created_at",
        }
        assert UUID_RE.fullmatch(body["bulk_payment_id"])
        assert body["payer_firm_uuid"] == payer
        assert body["total"] == total
        assert AMOUNT_OUT_RE.fullmatch(total)
        assert datetime.fromisoformat(body["created_at"]).tzinfo is not None
        ids = [item["id"] for item in body["payments"]]
        assert all(isinstance(item_id, int) and not isinstance(item_id, bool) for item_id in ids)
        assert len(set(ids)) == len(ids)
        assert [{k: v for k, v in item.items() if k != "id"} for item in body["payments"]] == [
            {"payee_firm_uuid": payee, "amount": amount, "description": description}
            for payee, amount, description in payments
        ]
        return body


class Db:
    """Read-only queries on the service's database (role ``autotest_reader``, ``SELECT`` only).

    Used only for state the API does not expose (PRD Q-9: no read endpoints).
    """

    def __init__(self, conn: psycopg.Connection[tuple[Any, ...]]) -> None:
        self.conn = conn

    def _rows(self, sql: str, params: Mapping[str, Any] | None = None) -> list[tuple[Any, ...]]:
        return self.conn.execute(sql, params).fetchall()  # type: ignore[arg-type]

    def balance(self, firm: str) -> int:
        """The balance of ``firm`` in cents."""
        rows = self._rows("SELECT balance_cents FROM firms WHERE uuid = %(u)s::uuid", {"u": firm})
        assert len(rows) == 1, f"firm {firm} is not in the database"
        return int(rows[0][0])

    def require_balances(self, expected: Mapping[str, int]) -> None:
        """Given step: the firms have exactly the fixture balances, else the run must restart."""
        actual = {firm: self.balance(firm) for firm in expected}
        if actual != dict(expected):
            pytest.fail(
                f"fixture firms are not at their starting balances ({actual} != "
                f"{dict(expected)}); start from a clean state with `make autotest-up`",
                pytrace=False,
            )

    def state(self, *firms: str) -> FirmsState:
        """Balances of ``firms`` and the count of payments, ledger entries and bulk payments
        involving them (uuids not in the database are ignored)."""
        params = {"u": list(firms)}
        balances = self._rows(
            "SELECT uuid::text, balance_cents FROM firms WHERE uuid = ANY(%(u)s::uuid[]) "
            "ORDER BY uuid",
            params,
        )
        counts = self._rows(
            "WITH f AS (SELECT id FROM firms WHERE uuid = ANY(%(u)s::uuid[])) "
            "SELECT "
            "(SELECT count(*) FROM payments WHERE payer_firm_id IN (SELECT id FROM f) "
            "   OR payee_firm_id IN (SELECT id FROM f)), "
            "(SELECT count(*) FROM ledger_entries WHERE firm_id IN (SELECT id FROM f)), "
            "(SELECT count(*) FROM bulk_payments WHERE payer_firm_id IN (SELECT id FROM f))",
            params,
        )[0]
        return FirmsState(
            balances=tuple((str(u), int(b)) for u, b in balances),
            payments=int(counts[0]),
            ledger_entries=int(counts[1]),
            bulk_payments=int(counts[2]),
        )

    def key_is_stored(self, key: str) -> bool:
        """Whether the service stored (consumed) the idempotency ``key``."""
        rows = self._rows("SELECT 1 FROM idempotency_keys WHERE key = %(k)s", {"k": key})
        return bool(rows)

    def bulk_payments_for_key(self, key: str) -> int:
        """How many bulk payments (ledger transactions) were made under ``key``."""
        rows = self._rows(
            "SELECT count(*) FROM bulk_payments WHERE idempotency_key = %(k)s", {"k": key}
        )
        return int(rows[0][0])

    def payments_of(self, payer: str) -> list[tuple[int, str, int, str]]:
        """Stored payments of ``payer`` in id order: ``(id, payee uuid, cents, description)``."""
        rows = self._rows(
            "SELECT p.id, payee.uuid::text, p.amount_cents, p.description "
            "FROM payments p "
            "JOIN firms payer ON payer.id = p.payer_firm_id "
            "JOIN firms payee ON payee.id = p.payee_firm_id "
            "WHERE payer.uuid = %(u)s::uuid ORDER BY p.id",
            {"u": payer},
        )
        return [(int(i), str(u), int(c), str(d)) for i, u, c, d in rows]

    def ledger_of(self, bulk_payment_id: str) -> list[tuple[str, int | None, int]]:
        """Ledger entries of one bulk payment (its public uuid): the debit (no payment) first,
        then the credits in payment id order: ``(firm uuid, payment id or None, signed cents)``."""
        rows = self._rows(
            "SELECT f.uuid::text, e.payment_id, e.amount_cents "
            "FROM ledger_entries e "
            "JOIN bulk_payments b ON b.id = e.bulk_payment_id "
            "JOIN firms f ON f.id = e.firm_id "
            "WHERE b.uuid = %(b)s::uuid ORDER BY e.payment_id NULLS FIRST, e.id",
            {"b": bulk_payment_id},
        )
        return [(str(u), None if p is None else int(p), int(c)) for u, p, c in rows]

    def unreconciled_firms(self, *firms: str) -> list[str]:
        """Firms (all of them if none given) whose balance differs from opening balance plus
        the sum of their ledger entries (FR-10)."""
        rows = self._rows(
            "SELECT f.uuid::text FROM firms f "
            "LEFT JOIN ledger_entries e ON e.firm_id = f.id "
            "WHERE cardinality(%(u)s::uuid[]) = 0 OR f.uuid = ANY(%(u)s::uuid[]) "
            "GROUP BY f.id "
            "HAVING f.balance_cents <> f.opening_balance_cents + coalesce(sum(e.amount_cents), 0) "
            "ORDER BY f.id",
            {"u": list(firms)},
        )
        return [str(r[0]) for r in rows]

    def unbalanced_bulk_payments(self) -> list[str]:
        """Bulk payments whose entries do not sum to zero, whose single debit is not minus the
        total, or whose credits do not match their payments one to one (FR-10, NFR-4)."""
        rows = self._rows(
            "SELECT b.uuid::text FROM bulk_payments b "
            "JOIN ledger_entries e ON e.bulk_payment_id = b.id "
            "GROUP BY b.id "
            "HAVING sum(e.amount_cents) <> 0 "
            "   OR count(*) FILTER (WHERE e.payment_id IS NULL) <> 1 "
            "   OR sum(e.amount_cents) FILTER (WHERE e.payment_id IS NULL) <> -b.total_cents "
            "   OR count(*) FILTER (WHERE e.payment_id IS NOT NULL) "
            "      <> (SELECT count(*) FROM payments p WHERE p.bulk_payment_id = b.id) "
            "UNION "
            "SELECT b.uuid::text FROM bulk_payments b "
            "WHERE NOT EXISTS (SELECT 1 FROM ledger_entries e WHERE e.bulk_payment_id = b.id) "
            "UNION "
            "SELECT b.uuid::text FROM bulk_payments b "
            "JOIN payments p ON p.bulk_payment_id = b.id "
            "LEFT JOIN ledger_entries e ON e.payment_id = p.id "
            "WHERE e.id IS NULL OR e.amount_cents <> p.amount_cents "
            "   OR e.firm_id <> p.payee_firm_id",
        )
        return [str(r[0]) for r in rows]

    def balance_totals(self) -> tuple[int, int]:
        """``(sum of all balances, sum of all opening balances)`` in cents."""
        row = self._rows(
            "SELECT coalesce(sum(balance_cents), 0), coalesce(sum(opening_balance_cents), 0) "
            "FROM firms"
        )[0]
        return int(row[0]), int(row[1])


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
