"""``POST /v1/bulk-payments``: one case per outcome, status and exact body per api/openapi.yaml.

docs/architecture.md section 10, API. The validation table lives in
``tests/unit/test_parse_command.py`` and the stored state in ``tests/integration``; these tests
prove the HTTP wiring: status, ``application/json``, exact contract body.
"""

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.application.ports import UnitOfWork
from firm_payments.domain.firm import Firm
from firm_payments.interface.routes import build_http_app
from firm_payments.interface.schemas import BulkPaymentResponse, ErrorResponse

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy import Engine

    from tests.api.conftest import ClientFor, Post
    from tests.conftest import CreateFirms, DbState

pytestmark = pytest.mark.integration

SAMPLE_REQUEST_FILE = Path(__file__).resolve().parents[2] / "scripts" / "sample_request.json"
PINECREST = "3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"
LOPEZ = "8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"
NAIR = "e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"
INTERNAL_ERROR = {"error": {"code": "internal_error", "message": "Internal server error."}}


def new_key() -> str:
    """A fresh valid idempotency key (a UUID, as the contract suggests)."""
    return str(uuid4())


def body(payer: Firm | str, *payments: tuple[str, Firm | str, str]) -> dict[str, Any]:
    """A request body; ``payments`` are ``(amount, payee, description)``."""

    def uuid_of(firm: Firm | str) -> str:
        return str(firm.uuid) if isinstance(firm, Firm) else firm

    return {
        "payer_firm_uuid": uuid_of(payer),
        "payments": [
            {"amount": amount, "payee_firm_uuid": uuid_of(payee), "description": text}
            for amount, payee, text in payments
        ],
    }


def test_sample_request_returns_201_with_the_contract_body(
    seeded_sample_firms: tuple[Firm, ...], client: "TestClient", post: "Post"
) -> None:
    """The task's sample request -> 201; amounts with two decimals, the server total,
    the payments in request order with their ids."""
    # When Pinecrest sends the sample request
    response = post(client, SAMPLE_REQUEST_FILE.read_bytes(), new_key())

    # Then the response is the contract's 201 body
    assert response.status_code == 201, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "payer_firm_uuid": PINECREST,
        "total": "13251.25",
        "payments": [
            {
                "id": 1,
                "payee_firm_uuid": NAIR,
                "amount": "6250.00",
                "description": "Overflow returns, August 2026",
            },
            {
                "id": 2,
                "payee_firm_uuid": NAIR,
                "amount": "5800.50",
                "description": "Amended returns, August 2026",
            },
            {
                "id": 3,
                "payee_firm_uuid": LOPEZ,
                "amount": "1200.75",
                "description": "Bookkeeping cleanup, 3 clients",
            },
        ],
    }
    BulkPaymentResponse.model_validate(response.json())


def test_insufficient_funds_returns_422_with_the_denial_body(
    create_firms: "CreateFirms", client: "TestClient", post: "Post"
) -> None:
    """A payer with $100.00 sends $100.01 -> 422 ``insufficient_funds``."""
    payer, payee = create_firms(10_000, 0)

    response = post(client, body(payer, ("100.01", payee, "Too much")), new_key())

    assert response.status_code == 422, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "error": {
            "code": "insufficient_funds",
            "message": (
                "The paying firm does not have enough funds for all payments in the request."
            ),
        }
    }


def test_invalid_body_returns_400_with_details(
    migrated_database: None, client: "TestClient", post: "Post"
) -> None:
    """An amount with three decimals in the second payment -> the contract's 400
    example exactly."""
    request = body(PINECREST, ("10.00", NAIR, "Fine"), ("1.234", LOPEZ, "Three decimals"))

    response = post(client, request, new_key())

    assert response.status_code == 400, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "error": {
            "code": "invalid_request",
            "message": "The request is invalid.",
            "details": [
                {
                    "field": "payments[1].amount",
                    "issue": (
                        "must be a string of dollars with at most two decimals, greater than zero"
                    ),
                }
            ],
        }
    }
    ErrorResponse.model_validate(response.json())


def test_missing_idempotency_key_returns_400_naming_the_header(
    migrated_database: None, client: "TestClient", post: "Post"
) -> None:
    """A valid body without ``Idempotency-Key`` -> 400 naming the header."""
    response = post(client, body(PINECREST, ("10.00", NAIR, "Fees")), None)

    assert response.status_code == 400, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "error": {
            "code": "invalid_request",
            "message": "The request is invalid.",
            "details": [
                {
                    "field": "Idempotency-Key",
                    "issue": "required; 1 to 64 characters from A-Z, a-z, 0-9, '_' and '-'",
                }
            ],
        }
    }


def test_conflicting_repeat_returns_409(
    create_firms: "CreateFirms", client: "TestClient", post: "Post"
) -> None:
    """A key reused by the same payer with another amount -> 409
    ``idempotency_key_conflict``."""
    # Given a payer that got 201 under a key
    payer, payee = create_firms(10_000, 0)
    key = new_key()
    first = post(client, body(payer, ("10.00", payee, "Fees")), key)
    assert first.status_code == 201, first.text

    # When it sends another amount with the same key
    response = post(client, body(payer, ("10.01", payee, "Fees")), key)

    # Then it is a conflict
    assert response.status_code == 409, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "error": {
            "code": "idempotency_key_conflict",
            "message": "This Idempotency-Key was already used with a different request.",
        }
    }


LEAKY_SQL = "SELECT balance_cents FROM firms WHERE uuid = 'secret-uuid'"


def internal_failure() -> UnitOfWork:
    """A unit-of-work factory that fails with an unexpected error quoting SQL."""
    raise RuntimeError(LEAKY_SQL)


def database_failure() -> UnitOfWork:
    """A unit-of-work factory that fails with a driver error carrying SQL and parameters."""
    raise ProgrammingError(
        LEAKY_SQL,
        {"uuid": "secret-uuid"},
        psycopg.errors.UndefinedTable('relation "firms" does not exist'),
    )


@pytest.mark.parametrize(
    "factory",
    [
        pytest.param(internal_failure, id="forced internal error"),
        pytest.param(database_failure, id="forced database error"),
    ],
)
def test_unexpected_errors_return_500_without_internal_details(
    factory: Callable[[], UnitOfWork], client_for: "ClientFor", post: "Post"
) -> None:
    """An unexpected or database error -> 500 ``internal_error``; the body has no
    traceback, exception name, SQL, parameters or driver text."""
    # Given the app with a unit of work that fails
    app = build_http_app(MakeBulkPayment(factory), lambda: True, lambda: None)

    # When a valid request arrives
    with client_for(app) as test_client:
        response = post(test_client, body(PINECREST, ("10.00", NAIR, "Fees")), new_key())

    # Then the fixed 500 body is returned and nothing internal leaks
    assert response.status_code == 500
    assert response.headers["content-type"] == "application/json"
    assert response.json() == INTERNAL_ERROR
    for leak in ("Traceback", "SELECT", "secret", "firms", "Error", "psycopg", 'File "'):
        assert leak not in response.text


SERVICE_BUSY = {
    "error": {
        "code": "service_busy",
        "message": "The service is busy. Retry the request with the same Idempotency-Key.",
    }
}


@pytest.mark.concurrency
@pytest.mark.timeout(30)
def test_lock_timeout_on_a_held_payer_returns_503_and_does_not_consume_the_key(
    create_firms: "CreateFirms",
    owner_engine: "Engine",
    db_state: "DbState",
    client: "TestClient",
    post: "Post",
) -> None:
    """While another transaction holds the payer's row lock, the request waits at most
    the lock timeout (2 s), then gets 503 ``service_busy`` with ``Retry-After: 1``; nothing is
    stored, so a retry with the same key after the lock is released succeeds."""
    # Given a payer whose firms row is locked by another, still open transaction
    payer, payee = create_firms(10_000, 0)
    request = body(payer, ("10.00", payee, "Fees"))
    key = new_key()
    with owner_engine.connect() as holder, holder.begin():
        holder.execute(
            text("SELECT id FROM firms WHERE id = :id FOR UPDATE"), {"id": payer.id}
        ).scalar_one()

        # When the request arrives while the lock is held
        response = post(client, request, key)

    # Then it is answered 503 with the contract body and Retry-After
    assert response.status_code == 503, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.headers["retry-after"] == "1"
    assert response.json() == SERVICE_BUSY
    ErrorResponse.model_validate(response.json())
    # And nothing changed: no stored request, no payment, no balance change
    assert db_state.requests(payer) == []
    assert db_state.payments(payer, payee) == []
    assert db_state.balances(payer, payee) == [10_000, 0]

    # When the client retries with the same key after the lock is released
    retry = post(client, request, key)

    # Then the key was not consumed: the payment is made once
    assert retry.status_code == 201, retry.text
    assert db_state.balances(payer, payee) == [9_000, 1_000]
