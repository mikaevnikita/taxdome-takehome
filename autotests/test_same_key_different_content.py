"""The same key with different content gets 409 and has no effect."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

PAYER = "ac160000-0000-4000-8000-000000000001"
PAYEE = "ac160000-0000-4000-8000-000000000002"
START = {PAYER: 100_000, PAYEE: 0}


def test_same_key_with_different_content_gets_409(api: "Api", db: "Db") -> None:
    """One representative difference, another amount (the full table is in the service's
    integration tests): a key already used by the payer, then a request with that key
    and a different amount -> 409 ``idempotency_key_conflict``; nothing changes after the first
    request (read through ``AUTOTEST_DB_URL``, read-only)."""
    # Given: a key already used by the payer for a request that got 201
    db.require_balances(START)
    key = api.new_key()
    first = api.post(
        {
            "payer_firm_uuid": PAYER,
            "payments": [
                {"amount": "300", "payee_firm_uuid": PAYEE, "description": "Conflicting key"}
            ],
        },
        key,
    )
    first_body = api.assert_result(first, PAYER, [(PAYEE, "300.00", "Conflicting key")], "300.00")

    # When: the payer sends a request with that key and a different amount
    response = api.post(
        {
            "payer_firm_uuid": PAYER,
            "payments": [
                {"amount": "301", "payee_firm_uuid": PAYEE, "description": "Conflicting key"}
            ],
        },
        key,
    )

    # Then: 409, and the state is exactly what the first request left
    api.assert_error(response, 409, "idempotency_key_conflict")
    assert db.payments_of(PAYER) == [
        (first_body["payments"][0]["id"], PAYEE, 30_000, "Conflicting key")
    ]
    assert db.stored_requests(PAYER) == [(key, 201)]
    assert db.balances(PAYER, PAYEE) == {PAYER: 70_000, PAYEE: 30_000}
