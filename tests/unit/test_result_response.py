"""``result_response`` renders an accepted bulk payment as the contract's 201 body.

Contract ``BulkPaymentResult`` (api/openapi.yaml): exactly ``bulk_payment_id``,
``payer_firm_uuid``, ``total``, ``payments`` (request order; each exactly ``id``,
``payee_firm_uuid``, ``amount``, ``description``) and ``created_at``; amounts with exactly two
decimals, uuids lowercase hyphenated, ``created_at`` ISO 8601 in UTC.

Only the rendering edge cases live here; the full 201 body of the task sample is asserted
exactly by ``tests/api/test_bulk_payments_happy_path.py``.
"""

import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

from firm_payments.application.dto import BulkPaymentResult, CreatedPayment
from firm_payments.domain.money import Money
from firm_payments.interface.routes import result_response

PAYER = UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41")
NAIR = UUID("e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25")
LOPEZ = UUID("8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10")
BULK = UUID("0b6f3c1e-5d2a-4f8b-9c71-2e4d6a8f1b30")
CREATED_AT = datetime(2026, 12, 4, 10, 15, 30, 123456, tzinfo=UTC)


def body_of(result: BulkPaymentResult) -> dict[str, object]:
    """Decoded JSON body of ``result_response(result)``."""
    decoded = json.loads(bytes(result_response(result).body))
    assert isinstance(decoded, dict)
    return decoded


def test_created_at_is_rendered_in_utc_whatever_the_input_time_zone() -> None:
    """Contract ``created_at``: ISO 8601 in UTC; the instant is preserved."""
    plus_two = datetime(2026, 12, 4, 12, 15, 30, 123456, tzinfo=timezone(timedelta(hours=2)))
    result = BulkPaymentResult(
        BULK, PAYER, Money(1), (CreatedPayment(9, NAIR, Money(1), "x"),), plus_two
    )

    rendered = body_of(result)["created_at"]

    assert isinstance(rendered, str)
    parsed = datetime.fromisoformat(rendered)
    assert parsed.utcoffset() == timedelta(0)
    assert parsed == CREATED_AT


def test_small_amounts_and_large_ids_are_rendered_exactly() -> None:
    """Contract ``AmountOut`` and ``int64`` ids: "0.01", "0.10", 64-bit ids unchanged."""
    result = BulkPaymentResult(
        BULK,
        PAYER,
        Money(11),
        (
            CreatedPayment(9_007_199_254_740_993, NAIR, Money(1), "One cent"),
            CreatedPayment(9_007_199_254_740_994, LOPEZ, Money(10), "Ten cents"),
        ),
        CREATED_AT,
    )

    body = body_of(result)

    assert body["total"] == "0.11"
    assert body["payments"] == [
        {
            "id": 9_007_199_254_740_993,
            "payee_firm_uuid": str(NAIR),
            "amount": "0.01",
            "description": "One cent",
        },
        {
            "id": 9_007_199_254_740_994,
            "payee_firm_uuid": str(LOPEZ),
            "amount": "0.10",
            "description": "Ten cents",
        },
    ]
