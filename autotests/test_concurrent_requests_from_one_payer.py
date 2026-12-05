"""Concurrent requests from one payer over both instances never overspend."""

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    import httpx

    from autotests.conftest import Api, Db

PAYER = "ac110000-0000-4000-8000-000000000001"
PAYEE = "ac110000-0000-4000-8000-000000000002"
START = {PAYER: 100_000, PAYEE: 0}
REQUESTS = 50
WAIT_SECONDS = 45


@pytest.mark.timeout(60)
def test_concurrent_requests_from_one_payer_never_overspend(api: "Api", db: "Db") -> None:
    """A payer with $1,000.00; 50 concurrent $100.00 requests, each with its own key,
    sent in parallel through nginx (round robin over both instances) -> exactly 10 x 201 and
    40 x 422 ``insufficient_funds``; payer balance $0.00; the balance check holds. Balances and
    payments are read through ``AUTOTEST_DB_URL`` (read-only)."""
    # Given: a payer with $1,000.00
    db.require_balances(START)
    body = {
        "payer_firm_uuid": PAYER,
        "payments": [
            {"amount": "100", "payee_firm_uuid": PAYEE, "description": "Concurrent payment"}
        ],
    }

    # When: 50 requests of $100.00, each with its own key, are sent at the same time
    def send(key: str) -> "httpx.Response":
        return api.post(body, key)

    keys = [api.new_key() for _ in range(REQUESTS)]
    with ThreadPoolExecutor(max_workers=REQUESTS) as pool:
        futures = [pool.submit(send, key) for key in keys]
        responses = [future.result(timeout=WAIT_SECONDS) for future in futures]

    # Then: exactly 10 accepted and 40 denied, each with its contract body
    accepted = [r for r in responses if r.status_code == 201]
    denied = [r for r in responses if r.status_code == 422]
    assert (len(accepted), len(denied)) == (10, 40), [r.status_code for r in responses]
    for response in accepted:
        api.assert_result(response, PAYER, [(PAYEE, "100.00", "Concurrent payment")], "100.00")
    for response in denied:
        api.assert_error(response, 422, "insufficient_funds")
    # Then: the payer is at $0.00, ten payments were made, and the balance check holds
    assert db.balances(PAYER, PAYEE) == {PAYER: 0, PAYEE: 100_000}
    assert len(db.payments_of(PAYER)) == 10
    db.assert_balance_check(START)
