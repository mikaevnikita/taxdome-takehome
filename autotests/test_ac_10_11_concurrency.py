"""AC-10 and AC-11: real parallel requests through nginx, which spreads them round robin over
both service instances (``app`` and ``app2``).

Final balances, payments and ledger entries are not exposed by the API (PRD Q-9), so they are
read with read-only queries through ``AUTOTEST_DB_URL`` after every request has finished.
"""

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import httpx
import pytest

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

AC10_PAYER = "ac100000-0000-4000-8000-000000000001"
AC10_PAYEE = "ac100000-0000-4000-8000-000000000002"
AC11_A = "ac110000-0000-4000-8000-000000000001"
AC11_B = "ac110000-0000-4000-8000-000000000002"
RESULT_TIMEOUT_S = 60


@pytest.mark.timeout(120)
def test_ac_10_fifty_concurrent_100_dollar_requests_from_1000_dollars_pay_exactly_ten(
    api: "Api", db: "Db"
) -> None:
    """AC-10 (FR-9, NFR-1, NFR-2): a payer with $1,000.00; 50 concurrent requests of $100.00,
    spread over the instances -> exactly 10 get 201 and 40 get 422 ``insufficient_funds``;
    payer balance $0.00, never negative; only the accepted requests wrote payments and ledger
    entries."""
    # Given a payer with $1,000.00
    db.require_balances({AC10_PAYER: 100_000, AC10_PAYEE: 0})
    requests = [
        (api.body(AC10_PAYER, [api.payment("100.00", AC10_PAYEE)]), api.new_key())
        for _ in range(50)
    ]

    # When 50 requests of $100.00 are sent at the same time
    with ThreadPoolExecutor(max_workers=50) as pool:
        futures = [pool.submit(api.post, body, key) for body, key in requests]
        responses = [future.result(timeout=RESULT_TIMEOUT_S) for future in futures]

    # Then exactly 10 are accepted and 40 denied for insufficient funds
    accepted = [r for r in responses if r.status_code == 201]
    denied = [r for r in responses if r.status_code == 422]
    assert len(accepted) == 10, [r.status_code for r in responses]
    assert len(denied) == 40, [r.status_code for r in responses]
    for response in accepted:
        api.assert_result(
            response,
            payer=AC10_PAYER,
            payments=[(AC10_PAYEE, "100.00", "Autotest payment")],
            total="100.00",
        )
    for response in denied:
        api.assert_error(response, 422, "insufficient_funds")
    # and the payer is at $0.00, the payee got $1,000.00, only 10 payments were recorded
    state = db.state(AC10_PAYER, AC10_PAYEE)
    assert dict(state.balances) == {AC10_PAYER: 0, AC10_PAYEE: 100_000}
    assert (state.payments, state.bulk_payments, state.ledger_entries) == (10, 10, 20)
    assert db.unreconciled_firms(AC10_PAYER, AC10_PAYEE) == []


@pytest.mark.timeout(120)
def test_ac_11_concurrent_payments_in_opposite_directions_all_finish_and_balances_agree(
    api: "Api", db: "Db"
) -> None:
    """AC-11 (NFR-2, NFR-7): firms A and B with $1,000.00 each; 20 requests A->B and 20 B->A
    of $60.00, interleaved and concurrent -> every request finishes within the timeout with 201
    or 422 ``insufficient_funds`` (no deadlock, no 5xx); balances follow exactly from the
    accepted requests; the total is conserved and the ledger agrees."""
    # Given A and B with $1,000.00 each
    db.require_balances({AC11_A: 100_000, AC11_B: 100_000})
    requests: list[tuple[str, dict[str, object], str]] = []
    for _ in range(20):
        requests.append(("A->B", api.body(AC11_A, [api.payment("60.00", AC11_B)]), api.new_key()))
        requests.append(("B->A", api.body(AC11_B, [api.payment("60.00", AC11_A)]), api.new_key()))

    # When all 40 are sent at the same time
    with ThreadPoolExecutor(max_workers=40) as pool:
        futures = [(d, pool.submit(api.post, body, key)) for d, body, key in requests]
        responses: list[tuple[str, httpx.Response]] = [
            (d, future.result(timeout=RESULT_TIMEOUT_S)) for d, future in futures
        ]

    # Then every request finished with 201 or 422 insufficient_funds
    assert {r.status_code for _, r in responses} <= {201, 422}, [
        (r.status_code, r.text) for _, r in responses if r.status_code not in (201, 422)
    ]
    for _, response in responses:
        if response.status_code == 422:
            api.assert_error(response, 422, "insufficient_funds")
    a_to_b = sum(1 for d, r in responses if d == "A->B" and r.status_code == 201)
    b_to_a = sum(1 for d, r in responses if d == "B->A" and r.status_code == 201)
    # and the balances follow exactly from the accepted requests; the total is conserved
    state = db.state(AC11_A, AC11_B)
    assert dict(state.balances) == {
        AC11_A: 100_000 - 6_000 * a_to_b + 6_000 * b_to_a,
        AC11_B: 100_000 - 6_000 * b_to_a + 6_000 * a_to_b,
    }
    assert (state.payments, state.bulk_payments) == (a_to_b + b_to_a, a_to_b + b_to_a)
    assert state.ledger_entries == 2 * (a_to_b + b_to_a)
    assert db.unreconciled_firms(AC11_A, AC11_B) == []
