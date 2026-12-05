"""The schema mechanism behind one key -> one request, under real concurrency (ADR 0003).

Two transactions claim the same idempotency key with
``INSERT ... ON CONFLICT (key) DO NOTHING RETURNING key``. The primary key makes the second
claim wait for the first transaction; it then returns no row if the first committed, or wins the
key if the first rolled back (so a key is never consumed by a failed request).

Each test has a timeout; the waiting transaction also has ``lock_timeout`` so it cannot hang.
Keys are random, rows are committed (the next session starts from a clean schema).
"""

from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text

pytestmark = [pytest.mark.integration, pytest.mark.concurrency]

CLAIM = text(
    "INSERT INTO idempotency_keys (key, request_hash) VALUES (:key, :hash) "
    "ON CONFLICT (key) DO NOTHING RETURNING key"
)
WAIT_BEFORE_FIRST_FINISHES_SECONDS = 0.5
RESULT_TIMEOUT_SECONDS = 10


def claim_in_own_transaction(engine: Engine, key: str, request_hash: str) -> list[str]:
    """Claim ``key`` in a new committed transaction; return the keys the claim inserted."""
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL lock_timeout = '10s'"))
        return [
            str(value)
            for value in conn.execute(CLAIM, {"key": key, "hash": request_hash}).scalars()
        ]


def stored_hashes(engine: Engine, key: str) -> list[str]:
    """``request_hash`` values stored for ``key`` (at most one by the primary key)."""
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT request_hash FROM idempotency_keys WHERE key = :k"), {"k": key}
        ).scalars()
        return [str(value) for value in rows]


def assert_still_waiting(future: Future[list[str]]) -> None:
    """The second claim must not finish while the first transaction is open."""
    with pytest.raises(FutureTimeoutError):
        future.result(timeout=WAIT_BEFORE_FIRST_FINISHES_SECONDS)


@pytest.mark.timeout(30)
def test_second_claim_of_a_key_waits_for_the_first_and_inserts_nothing_after_its_commit(
    migrated_database: None, app_engine: Engine
) -> None:
    """AC-14b basis: one key -> one row; the late claimer sees it was already taken."""
    key = f"race-{uuid4().hex}"
    with app_engine.connect() as first, ThreadPoolExecutor(max_workers=1) as pool:
        # Given a first transaction that claimed the key but has not committed
        first_tx = first.begin()
        assert [str(v) for v in first.execute(CLAIM, {"key": key, "hash": "first"}).scalars()] == [
            key
        ]

        # When a second transaction claims the same key
        second = pool.submit(claim_in_own_transaction, app_engine, key, "second")

        # Then it waits until the first commits, and then inserts nothing
        assert_still_waiting(second)
        first_tx.commit()
        assert second.result(timeout=RESULT_TIMEOUT_SECONDS) == []

    assert stored_hashes(app_engine, key) == ["first"]


@pytest.mark.timeout(30)
def test_second_claim_of_a_key_wins_it_when_the_first_transaction_rolls_back(
    migrated_database: None, app_engine: Engine
) -> None:
    """ADR 0003: a rolled-back request (e.g. 503) does not consume its key."""
    key = f"race-{uuid4().hex}"
    with app_engine.connect() as first, ThreadPoolExecutor(max_workers=1) as pool:
        # Given a first transaction that claimed the key but has not finished
        first_tx = first.begin()
        assert [str(v) for v in first.execute(CLAIM, {"key": key, "hash": "first"}).scalars()] == [
            key
        ]

        # When a second transaction claims it and the first rolls back
        second = pool.submit(claim_in_own_transaction, app_engine, key, "second")
        assert_still_waiting(second)
        first_tx.rollback()

        # Then the second claim inserts the key
        assert second.result(timeout=RESULT_TIMEOUT_SECONDS) == [key]

    assert stored_hashes(app_engine, key) == ["second"]
