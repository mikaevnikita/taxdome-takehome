"""An invalid request body is rejected with 400 and has no effect."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

PAYER = "ac060000-0000-4000-8000-000000000001"
PAYEE = "ac060000-0000-4000-8000-000000000002"
START = {PAYER: 10_000, PAYEE: 0}


def test_rejects_request_with_a_missing_field(api: "Api", db: "Db") -> None:
    """One representative case (the full table is in the service's unit tests): a payment
    without ``payee_firm_uuid`` -> 400 ``invalid_request`` naming the field; nothing changes and
    nothing is stored (read through ``AUTOTEST_DB_URL``, read-only)."""
    # Given: a payer with funds and an otherwise valid request missing a required field
    db.require_balances(START)
    body = {
        "payer_firm_uuid": PAYER,
        "payments": [{"amount": "10", "description": "Missing payee"}],
    }

    # When: it is sent with a valid key
    response = api.post(body, api.new_key())

    # Then: 400 naming the missing field; no payment, no stored request, no balance change
    api.assert_invalid(response, "payments[0].payee_firm_uuid", "is required")
    assert db.payments_of(PAYER) == []
    assert db.stored_requests(PAYER) == []
    assert db.balances(PAYER, PAYEE) == START
