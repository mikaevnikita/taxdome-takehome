"""A payer that cannot cover the whole request is denied with 422."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

PAYER = "ac020000-0000-4000-8000-000000000001"
PAYEE = "ac020000-0000-4000-8000-000000000002"
START = {PAYER: 10_000, PAYEE: 0}


def test_denies_whole_request_when_funds_are_insufficient(api: "Api", db: "Db") -> None:
    """A payer with $100.00 sends payments totalling $100.01 -> 422
    ``insufficient_funds``; no payment recorded and no balance changed (read through
    ``AUTOTEST_DB_URL``, read-only)."""
    # Given: a payer with $100.00
    db.require_balances(START)
    body = {
        "payer_firm_uuid": PAYER,
        "payments": [
            {"amount": "60", "payee_firm_uuid": PAYEE, "description": "Insufficient funds, first"},
            {
                "amount": "40.01",
                "payee_firm_uuid": PAYEE,
                "description": "Insufficient funds, second",
            },
        ],
    }

    # When: it sends payments totalling $100.01
    response = api.post(body, api.new_key())

    # Then: the whole request is denied and nothing moves
    api.assert_error(response, 422, "insufficient_funds")
    assert db.payments_of(PAYER) == []
    assert db.balances(PAYER, PAYEE) == START
