"""A request without an Idempotency-Key is not processed."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

PAYER = "ac070000-0000-4000-8000-000000000001"
PAYEE = "ac070000-0000-4000-8000-000000000002"
START = {PAYER: 10_000, PAYEE: 0}
KEY_ISSUE = "required; 1 to 64 characters from A-Z, a-z, 0-9, '_' and '-'"


def test_rejects_request_without_idempotency_key(api: "Api", db: "Db") -> None:
    """A request that would succeed, sent without ``Idempotency-Key`` -> 400
    ``invalid_request`` naming the header; nothing changes and nothing is remembered (read
    through ``AUTOTEST_DB_URL``, read-only)."""
    # Given: a payer with funds and a valid request it can cover
    db.require_balances(START)
    body = {
        "payer_firm_uuid": PAYER,
        "payments": [
            {"amount": "10", "payee_firm_uuid": PAYEE, "description": "No idempotency key"}
        ],
    }

    # When: it is sent without the Idempotency-Key header
    response = api.post(body, None)

    # Then: 400 naming the key; no payment, no stored request, no balance change
    api.assert_invalid(response, "Idempotency-Key", KEY_ISSUE)
    assert db.payments_of(PAYER) == []
    assert db.stored_requests(PAYER) == []
    assert db.balances(PAYER, PAYEE) == START
