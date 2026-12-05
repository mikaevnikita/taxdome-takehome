"""``POST /v1/bulk-payments`` on the happy path and the mandatory ``Idempotency-Key``.

The service is built by ``build_app`` on the real test database and driven through
``TestClient``. Covers AC-1 (sample request, including the exact contract 201 body
``BulkPaymentResult``), AC-3 (exact balance), AC-4 (amount formats) and AC-6a (missing or
malformed key -> 400 naming ``Idempotency-Key``, nothing written).
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, text

from firm_payments.domain.firm import Firm
from firm_payments.interface.schemas import BulkPaymentResponse

if TYPE_CHECKING:
    from tests.api.conftest import Api

pytestmark = pytest.mark.integration

SAMPLE_REQUEST = Path(__file__).resolve().parents[2] / "scripts" / "sample_request.json"
RESULT_KEYS = {"bulk_payment_id", "payer_firm_uuid", "total", "payments", "created_at"}
PAYMENT_KEYS = {"id", "payee_firm_uuid", "amount", "description"}
CreateFirms = Callable[..., tuple[Firm, ...]]


# --- helpers: rows of one bulk payment -----------------------------------------------------


def stored_bulk_payment(engine: Engine, key: str) -> tuple[int, UUID, int, int, datetime]:
    """``(id, uuid, payer_firm_id, total_cents, created_at)`` of the bulk payment of ``key``."""
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT id, uuid, payer_firm_id, total_cents, created_at FROM bulk_payments "
                "WHERE idempotency_key = :k"
            ),
            {"k": key},
        ).one()
    return int(row[0]), row[1], int(row[2]), int(row[3]), row[4]


def stored_payments(engine: Engine, bulk_id: int) -> list[tuple[int, int, int, int, str]]:
    """``(id, payer, payee, amount_cents, description)`` of a bulk payment, by id."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, payer_firm_id, payee_firm_id, amount_cents, description "
                "FROM payments WHERE bulk_payment_id = :b ORDER BY id"
            ),
            {"b": bulk_id},
        ).tuples()
        return [(int(i), int(a), int(b), int(c), str(d)) for i, a, b, c, d in rows]


def stored_entries(engine: Engine, bulk_id: int) -> list[tuple[int, int | None, int]]:
    """``(firm_id, payment_id, amount_cents)`` of a bulk payment's ledger entries, by id."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT firm_id, payment_id, amount_cents FROM ledger_entries "
                "WHERE bulk_payment_id = :b ORDER BY id"
            ),
            {"b": bulk_id},
        ).tuples()
        return [(int(f), None if p is None else int(p), int(a)) for f, p, a in rows]


def without_created_at(body: dict[str, Any]) -> dict[str, Any]:
    """``body`` without its ``created_at`` (checked separately against the database)."""
    return {name: value for name, value in body.items() if name != "created_at"}


# --- AC-1: the sample request from the task ------------------------------------------------


@pytest.mark.timeout(60)
def test_sample_request_from_the_task_is_accepted_with_the_expected_balances(
    seeded_sample_firms: tuple[Firm, ...],
    api: "Api",
    owner_engine: Engine,
) -> None:
    """AC-1: 201; three payments; Pinecrest 36,748.75, Lopez 1,700.75, Nair 14,050.50;
    total 13,251.25. The body is exactly the contract ``BulkPaymentResult``: exact keys,
    request order, two-decimal amounts, ``created_at`` in UTC equal to the stored creation time."""
    # Given the three firms seeded as in docs/REQ.md
    pinecrest, lopez, nair = seeded_sample_firms
    key = api.new_key()

    # When Pinecrest sends the sample request (scripts/sample_request.json, as `make sample`)
    response = api.post(SAMPLE_REQUEST.read_bytes(), key)

    # Then it is accepted
    assert response.status_code == 201, response.text
    assert response.headers["content-type"] == "application/json"

    # And the balances are exactly those of the task
    assert api.db.balances(pinecrest, lopez, nair) == [3_674_875, 170_075, 1_405_050]

    # And one bulk payment with three payments (in request order) was recorded
    bulk_id, bulk_uuid, payer_id, total, created_at = stored_bulk_payment(owner_engine, key)
    assert (payer_id, total) == (pinecrest.id, 1_325_125)
    payments = stored_payments(owner_engine, bulk_id)
    assert [row[1:] for row in payments] == [
        (1, 3, 625_000, "Overflow returns, August 2026"),
        (1, 3, 580_050, "Amended returns, August 2026"),
        (1, 2, 120_075, "Bookkeeping cleanup, 3 clients"),
    ]
    ids = [row[0] for row in payments]
    assert ids == sorted(ids)

    # And the response is exactly the contract body describing those rows
    body = response.json()
    assert set(body) == RESULT_KEYS
    assert [set(payment) for payment in body["payments"]] == [PAYMENT_KEYS] * 3
    assert without_created_at(body) == {
        "bulk_payment_id": str(bulk_uuid),
        "payer_firm_uuid": "3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41",
        "total": "13251.25",
        "payments": [
            {
                "id": ids[0],
                "payee_firm_uuid": "e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25",
                "amount": "6250.00",
                "description": "Overflow returns, August 2026",
            },
            {
                "id": ids[1],
                "payee_firm_uuid": "e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25",
                "amount": "5800.50",
                "description": "Amended returns, August 2026",
            },
            {
                "id": ids[2],
                "payee_firm_uuid": "8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10",
                "amount": "1200.75",
                "description": "Bookkeeping cleanup, 3 clients",
            },
        ],
    }
    rendered_at = datetime.fromisoformat(body["created_at"])
    assert rendered_at.utcoffset() == timedelta(0)
    assert rendered_at == created_at
    BulkPaymentResponse.model_validate(body)

    # And the ledger transaction is balanced and every firm reconciles
    assert sorted(stored_entries(owner_engine, bulk_id), key=lambda e: e[1] or 0) == [
        (1, None, -1_325_125),
        (3, ids[0], 625_000),
        (3, ids[1], 580_050),
        (2, ids[2], 120_075),
    ]
    assert api.db.unreconciled_firms(pinecrest, lopez, nair) == []

    # And the outcome is stored under the key
    [(_, outcome)] = api.db.stored_key(key)
    assert outcome is not None


# --- AC-3: paying exactly the balance ------------------------------------------------------


@pytest.mark.timeout(60)
def test_payer_with_100_dollars_paying_exactly_100_dollars_ends_at_zero(
    create_firms: CreateFirms,
    api: "Api",
    owner_engine: Engine,
) -> None:
    """AC-3."""
    # Given a payer with exactly $100.00
    payer, first, second = create_firms(10_000, 0, 250)
    key = api.new_key()
    body = api.body(payer, ("60", first, "Most of it"), ("40.00", second, "The rest"))

    # When it pays $60 + $40.00
    response = api.post(body, key)

    # Then the request is accepted with the server-computed total and the payer is at $0.00
    assert response.status_code == 201, response.text
    assert response.json()["total"] == "100.00"
    assert [p["amount"] for p in response.json()["payments"]] == ["60.00", "40.00"]
    assert api.db.balances(payer, first, second) == [0, 6_000, 4_250]
    bulk_id, _, _, total, _ = stored_bulk_payment(owner_engine, key)
    assert total == 10_000
    assert sum(amount for _, _, amount in stored_entries(owner_engine, bulk_id)) == 0
    assert api.db.unreconciled_firms(payer, first, second) == []


# --- AC-4: amount formats ------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_amounts_from_the_task_are_stored_as_exact_cents_and_echoed_with_two_decimals(
    create_firms: CreateFirms,
    api: "Api",
    owner_engine: Engine,
) -> None:
    """AC-4: "300", "5800.5", "1200.75", "0.01" -> 30000, 580050, 120075, 1 cents."""
    # Given a payer and two payees, paid in an order unrelated to their ids
    payer, low, high = create_firms(1_000_000, 0, 0)
    key = api.new_key()
    body = api.body(
        payer,
        ("300", high, "Three hundred"),
        ("5800.5", low, "One decimal"),
        ("1200.75", high, "Two decimals"),
        ("0.01", low, "One cent"),
    )

    # When the request is sent
    response = api.post(body, key)

    # Then every amount is stored in exact cents, in request order
    assert response.status_code == 201, response.text
    bulk_id, _, _, total, _ = stored_bulk_payment(owner_engine, key)
    assert total == 730_126
    assert [(row[2], row[3]) for row in stored_payments(owner_engine, bulk_id)] == [
        (high.id, 30_000),
        (low.id, 580_050),
        (high.id, 120_075),
        (low.id, 1),
    ]
    # And the response echoes them with two decimals, in request order
    payload = response.json()
    assert payload["total"] == "7301.26"
    assert [(p["payee_firm_uuid"], p["amount"], p["description"]) for p in payload["payments"]] == [
        (str(high.uuid), "300.00", "Three hundred"),
        (str(low.uuid), "5800.50", "One decimal"),
        (str(high.uuid), "1200.75", "Two decimals"),
        (str(low.uuid), "0.01", "One cent"),
    ]
    assert api.db.balances(payer, low, high) == [269_874, 580_051, 150_075]


@pytest.mark.timeout(60)
def test_payer_and_payee_uuids_are_accepted_in_upper_case_and_returned_in_lower_case(
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """Contract ``Uuid`` accepts either letter case; responses use lowercase hyphenated uuids."""
    payer, payee = create_firms(1_000, 0)
    body = {
        "payer_firm_uuid": str(payer.uuid).upper(),
        "payments": [
            {"amount": "1", "payee_firm_uuid": str(payee.uuid).upper(), "description": "Case"}
        ],
    }

    response = api.post(body, api.new_key())

    assert response.status_code == 201, response.text
    assert response.json()["payer_firm_uuid"] == str(payer.uuid)
    assert response.json()["payments"][0]["payee_firm_uuid"] == str(payee.uuid)
    assert api.db.balances(payer, payee) == [900, 100]


# --- AC-6a: the mandatory Idempotency-Key ---------------------------------------------------


@pytest.mark.timeout(60)
@pytest.mark.parametrize(
    "key",
    [
        pytest.param(uuid4().hex + uuid4().hex, id="64 characters"),
        pytest.param(f"Az09_-{uuid4().hex}", id="every allowed character class"),
    ],
)
def test_accepts_every_key_of_the_allowed_alphabet_up_to_64_characters(
    key: str,
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """Contract ``^[A-Za-z0-9_-]{1,64}$``: boundary keys are valid and stored."""
    payer, payee = create_firms(100, 0)

    response = api.post(api.body(payer, ("1", payee, "Key check")), key)

    assert response.status_code == 201, response.text
    assert len(api.db.stored_key(key)) == 1
    assert api.db.balances(payer, payee) == [0, 100]


@pytest.mark.timeout(60)
@pytest.mark.parametrize(
    "key",
    [
        pytest.param(None, id="missing"),
        pytest.param("", id="empty"),
        pytest.param("a" * 65, id="65 characters"),
        pytest.param("has space", id="space"),
        pytest.param("dot.key", id="dot"),
        pytest.param("clé".encode(), id="non-ASCII letter"),
    ],
)
def test_rejects_a_missing_or_malformed_idempotency_key_with_400_and_writes_nothing(
    key: str | bytes | None,
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """AC-6a: an otherwise valid request without a valid key -> 400 naming ``Idempotency-Key``;
    no payment, ledger entry, key or balance change."""
    # Given an otherwise valid request that would succeed
    payer, payee = create_firms(10_000, 0)
    body = api.body(payer, ("25.50", payee, "Would succeed"))
    before = api.db.table_counts()

    # When it is sent without a valid key
    response = api.post(body, key)

    # Then it is rejected with the stable error body naming the header
    api.assert_invalid_request(response, ["Idempotency-Key"])

    # And nothing was written
    assert api.db.table_counts() == before
    assert api.db.balances(payer, payee) == [10_000, 0]

    # And the same body with a valid key is accepted (the key was the only problem)
    assert api.post(body, api.new_key()).status_code == 201
    assert api.db.balances(payer, payee) == [7_450, 2_550]


@pytest.mark.timeout(60)
def test_rejected_key_error_does_not_echo_the_key(
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """Issues are fixed texts; input values are never echoed."""
    payer, payee = create_firms(100, 0)
    bad_key = "echo-me-" + "x" * 60

    response = api.post(api.body(payer, ("1", payee, "x")), bad_key)

    assert response.status_code == 400
    assert bad_key not in response.text
