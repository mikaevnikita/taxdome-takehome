"""The task's sample request against the task's sample firms (as in `scripts/seed_sample.sql`)."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

PINECREST = "3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"
LOPEZ = "8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"
NAIR = "e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"


def test_sample_request_gives_the_balances_from_the_task(api: "Api", db: "Db") -> None:
    """The task's seed firms, the task's sample request -> 201 with total $13,251.25,
    three payments recorded and linked to the request, balances Pinecrest $36,748.75,
    Lopez $1,700.75, Nair $14,050.50. Payments, links and balances are read through
    ``AUTOTEST_DB_URL`` (read-only): the API has no read endpoints."""
    # Given: the three firms seeded with the task's statement, unchanged
    db.require_balances({PINECREST: 5_000_000, LOPEZ: 50_000, NAIR: 200_000})
    key = api.new_key()
    sample = {
        "payer_firm_uuid": PINECREST,
        "payments": [
            {
                "amount": "6250",
                "payee_firm_uuid": NAIR,
                "description": "Overflow returns, August 2026",
            },
            {
                "amount": "5800.5",
                "payee_firm_uuid": NAIR,
                "description": "Amended returns, August 2026",
            },
            {
                "amount": "1200.75",
                "payee_firm_uuid": LOPEZ,
                "description": "Bookkeeping cleanup, 3 clients",
            },
        ],
    }

    # When: Pinecrest sends the sample request
    response = api.post(sample, key)

    # Then: 201 with the created payments in request order and the total
    body = api.assert_result(
        response,
        PINECREST,
        [
            (NAIR, "6250.00", "Overflow returns, August 2026"),
            (NAIR, "5800.50", "Amended returns, August 2026"),
            (LOPEZ, "1200.75", "Bookkeeping cleanup, 3 clients"),
        ],
        "13251.25",
    )
    # Then: exactly these three payments are recorded, linked to the request stored as 201
    recorded = [
        (body["payments"][0]["id"], NAIR, 625_000, "Overflow returns, August 2026"),
        (body["payments"][1]["id"], NAIR, 580_050, "Amended returns, August 2026"),
        (body["payments"][2]["id"], LOPEZ, 120_075, "Bookkeeping cleanup, 3 clients"),
    ]
    assert db.payments_of(PINECREST) == recorded
    assert db.linked_payments(PINECREST, key) == recorded
    assert db.stored_requests(PINECREST) == [(key, 201)]
    # Then: the balances from the task
    assert db.balances(PINECREST, LOPEZ, NAIR) == {
        PINECREST: 3_674_875,
        LOPEZ: 170_075,
        NAIR: 1_405_050,
    }
