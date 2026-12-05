"""AC-14, AC-14a and AC-14b: the mandatory Idempotency-Key replays the first outcome, rejects a
reused key with another body, and moves money at most once under parallel retries.

Whether money moved again is not visible in the API (PRD Q-9), so balances, payments, ledger
entries and the bulk payments stored under a key are read with read-only queries through
``AUTOTEST_DB_URL``.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

AC14_PAYER = "ac140000-0000-4000-8000-000000000001"
AC14_PAYEE = "ac140000-0000-4000-8000-000000000002"
AC14_POOR_PAYER = "ac140000-0000-4000-8000-000000000003"
AC14_POOR_PAYEE = "ac140000-0000-4000-8000-000000000004"
AC14A_PAYER = "ac14a000-0000-4000-8000-000000000001"
AC14A_PAYEE = "ac14a000-0000-4000-8000-000000000002"
AC14B_PAYER = "ac14b000-0000-4000-8000-000000000001"
AC14B_PAYEE = "ac14b000-0000-4000-8000-000000000002"
RESULT_TIMEOUT_S = 60


def test_ac_14_repeated_accepted_request_gets_the_first_201_body_and_moves_no_money_again(
    api: "Api", db: "Db"
) -> None:
    """AC-14 (FR-12): a request accepted with 201 is sent again with the same key and the same
    body -> the same status and body (same bulk payment, payment ids, created_at); balances,
    payments and ledger unchanged by the repeat."""
    # Given a request that was accepted under a key
    key = api.new_key()
    request = api.body(AC14_PAYER, [api.payment("25.00", AC14_PAYEE, "replay me")])
    first = api.post(request, key)
    api.assert_result(
        first, payer=AC14_PAYER, payments=[(AC14_PAYEE, "25.00", "replay me")], total="25.00"
    )
    after_first = db.state(AC14_PAYER, AC14_PAYEE)

    # When it is sent again with the same key and body
    second = api.post(request, key)

    # Then the same status and body, and no money moved again
    assert second.status_code == 201
    assert second.json() == first.json()
    assert db.state(AC14_PAYER, AC14_PAYEE) == after_first
    assert db.bulk_payments_for_key(key) == 1


def test_ac_14_repeated_denied_request_gets_the_same_422_body_and_changes_nothing(
    api: "Api", db: "Db"
) -> None:
    """AC-14 (FR-12): a request denied with 422 is sent again with the same key and body ->
    the same 422 body; nothing changes."""
    # Given a request that was denied under a key ($10.01 from a $10.00 payer)
    key = api.new_key()
    request = api.body(AC14_POOR_PAYER, [api.payment("10.01", AC14_POOR_PAYEE)])
    first = api.post(request, key)
    api.assert_error(first, 422, "insufficient_funds")
    before = db.state(AC14_POOR_PAYER, AC14_POOR_PAYEE)

    # When it is sent again with the same key and body
    second = api.post(request, key)

    # Then the same status and body, and nothing changed
    api.assert_error(second, 422, "insufficient_funds")
    assert second.json() == first.json()
    assert db.state(AC14_POOR_PAYER, AC14_POOR_PAYEE) == before
    assert db.bulk_payments_for_key(key) == 0


def test_ac_14a_key_reused_with_another_body_gets_409_and_changes_nothing(
    api: "Api", db: "Db"
) -> None:
    """AC-14a (FR-12): a key already used for an accepted request is sent with another body
    (another amount) -> 409 ``idempotency_key_conflict``; nothing changes; the first request
    still replays its own result."""
    # Given a key already used for an accepted request
    key = api.new_key()
    request = api.body(AC14A_PAYER, [api.payment("5.00", AC14A_PAYEE)])
    first = api.post(request, key)
    assert first.status_code == 201, first.text
    before = db.state(AC14A_PAYER, AC14A_PAYEE)

    # When a request with that key and a different body is sent
    conflict = api.post(api.body(AC14A_PAYER, [api.payment("6.00", AC14A_PAYEE)]), key)

    # Then 409 idempotency_key_conflict, and nothing changed
    api.assert_error(conflict, 409, "idempotency_key_conflict")
    assert db.state(AC14A_PAYER, AC14A_PAYEE) == before
    assert db.bulk_payments_for_key(key) == 1
    # and the original request still gets its first result
    replay = api.post(request, key)
    assert replay.status_code == 201
    assert replay.json() == first.json()


@pytest.mark.timeout(120)
def test_ac_14b_identical_requests_with_one_key_in_parallel_move_money_exactly_once(
    api: "Api", db: "Db"
) -> None:
    """AC-14b (FR-12, NFR-2): 12 identical requests with the same key sent at the same time
    over both instances -> money moves exactly once; every response is the same 201 body or
    503 ``service_busy`` with ``Retry-After: 1``, never a second payment."""
    # Given a payer with funds and one key for one intended payment
    db.require_balances({AC14B_PAYER: 100_000, AC14B_PAYEE: 0})
    key = api.new_key()
    request = api.body(AC14B_PAYER, [api.payment("40.00", AC14B_PAYEE, "once")])

    # When 12 identical requests with that key are sent at the same time
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = [pool.submit(api.post, request, key) for _ in range(12)]
        responses = [future.result(timeout=RESULT_TIMEOUT_S) for future in futures]

    # Then every response is the one 201 result or a retryable busy error
    accepted = [r for r in responses if r.status_code == 201]
    busy = [r for r in responses if r.status_code == 503]
    assert len(accepted) + len(busy) == len(responses), [r.status_code for r in responses]
    assert accepted, "no request got the result"
    api.assert_result(
        accepted[0], payer=AC14B_PAYER, payments=[(AC14B_PAYEE, "40.00", "once")], total="40.00"
    )
    assert {json.dumps(r.json(), sort_keys=True) for r in accepted} == {
        json.dumps(accepted[0].json(), sort_keys=True)
    }
    for response in busy:
        api.assert_error(response, 503, "service_busy")
        assert response.headers["retry-after"] == "1"
    # and money moved exactly once
    assert db.bulk_payments_for_key(key) == 1
    state = db.state(AC14B_PAYER, AC14B_PAYEE)
    assert dict(state.balances) == {AC14B_PAYER: 96_000, AC14B_PAYEE: 4_000}
    assert (state.payments, state.bulk_payments, state.ledger_entries) == (1, 1, 2)
