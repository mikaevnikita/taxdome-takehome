"""Identical requests with one key sent in parallel move money exactly once."""

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    import httpx

    from autotests.conftest import Api, Db

PAYER = "ac180000-0000-4000-8000-000000000001"
PAYEE_1 = "ac180000-0000-4000-8000-000000000002"
PAYEE_2 = "ac180000-0000-4000-8000-000000000003"
START = {PAYER: 100_000, PAYEE_1: 0, PAYEE_2: 0}
REQUESTS = 10
WAIT_SECONDS = 45


@pytest.mark.timeout(60)
def test_concurrent_identical_requests_with_one_key_move_money_once(api: "Api", db: "Db") -> None:
    """A payer with funds; 10 identical requests with the same key sent in parallel
    through nginx (round robin over both instances) -> every response is the same 201 body; one
    stored request with one set of payments; money moved once; the balance check holds.
    Payments, stored requests and balances are read through ``AUTOTEST_DB_URL`` (read-only)."""
    # Given: a payer with $1,000.00 and one request with one key
    db.require_balances(START)
    key = api.new_key()
    body = {
        "payer_firm_uuid": PAYER,
        "payments": [
            {
                "amount": "120.50",
                "payee_firm_uuid": PAYEE_1,
                "description": "Identical request, first",
            },
            {
                "amount": "79.50",
                "payee_firm_uuid": PAYEE_2,
                "description": "Identical request, second",
            },
        ],
    }

    # When: the identical request is sent 10 times at the same time
    def send() -> "httpx.Response":
        return api.post(body, key)

    with ThreadPoolExecutor(max_workers=REQUESTS) as pool:
        futures = [pool.submit(send) for _ in range(REQUESTS)]
        responses = [future.result(timeout=WAIT_SECONDS) for future in futures]

    # Then: every response is the same 201 body
    first_body = api.assert_result(
        responses[0],
        PAYER,
        [
            (PAYEE_1, "120.50", "Identical request, first"),
            (PAYEE_2, "79.50", "Identical request, second"),
        ],
        "200.00",
    )
    for response in responses:
        assert response.status_code == 201, response.text
        assert response.json() == first_body
    # Then: one stored request with one set of payments; money moved once
    recorded = [
        (first_body["payments"][0]["id"], PAYEE_1, 12_050, "Identical request, first"),
        (first_body["payments"][1]["id"], PAYEE_2, 7_950, "Identical request, second"),
    ]
    assert db.stored_requests(PAYER) == [(key, 201)]
    assert db.payments_of(PAYER) == recorded
    assert db.linked_payments(PAYER, key) == recorded
    assert db.balances(PAYER, PAYEE_1, PAYEE_2) == {PAYER: 80_000, PAYEE_1: 12_050, PAYEE_2: 7_950}
    db.assert_balance_check(START)
