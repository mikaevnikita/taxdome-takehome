"""AC-1: the sample request of docs/REQ.md gives exactly the balances of the task.

Balances, payments and ledger entries are not exposed by the API (PRD Q-9), so they are read
with read-only queries through ``AUTOTEST_DB_URL``.
"""

import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

PINECREST = "3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"
LOPEZ = "8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"
NAIR = "e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"
SAMPLE_REQUEST = Path(__file__).resolve().parent.parent / "scripts" / "sample_request.json"


def test_ac_1_sample_request_pays_three_payments_and_gives_the_balances_of_the_task(
    api: "Api", db: "Db"
) -> None:
    """AC-1 (FR-1, FR-6, FR-8, FR-11): Pinecrest sends the sample request -> 201 with total
    $13,251.25; three payments stored; balances Pinecrest $36,748.75, Lopez $1,700.75,
    Nair $14,050.50; one ledger transaction of -total and one credit per payment."""
    # Given the three firms seeded as in docs/REQ.md
    db.require_balances({PINECREST: 5_000_000, LOPEZ: 50_000, NAIR: 200_000})
    sample = json.loads(SAMPLE_REQUEST.read_text())

    # When Pinecrest sends the sample request
    response = api.post(sample, api.new_key())

    # Then 201 with the three payments in request order (two to Nair) and the total
    body = api.assert_result(
        response,
        payer=PINECREST,
        payments=[
            (NAIR, "6250.00", "Overflow returns, August 2026"),
            (NAIR, "5800.50", "Amended returns, August 2026"),
            (LOPEZ, "1200.75", "Bookkeeping cleanup, 3 clients"),
        ],
        total="13251.25",
    )
    # and the balances of the task
    assert db.balance(PINECREST) == 3_674_875
    assert db.balance(LOPEZ) == 170_075
    assert db.balance(NAIR) == 1_405_050
    # and exactly these three payments are stored, with the ids of the response
    ids = [item["id"] for item in body["payments"]]
    assert db.payments_of(PINECREST) == [
        (ids[0], NAIR, 625_000, "Overflow returns, August 2026"),
        (ids[1], NAIR, 580_050, "Amended returns, August 2026"),
        (ids[2], LOPEZ, 120_075, "Bookkeeping cleanup, 3 clients"),
    ]
    # and one ledger transaction: the payer's debit and one credit per payment, summing to zero
    assert db.ledger_of(body["bulk_payment_id"]) == [
        (PINECREST, None, -1_325_125),
        (NAIR, ids[0], 625_000),
        (NAIR, ids[1], 580_050),
        (LOPEZ, ids[2], 120_075),
    ]
    assert db.unreconciled_firms(PINECREST, LOPEZ, NAIR) == []
