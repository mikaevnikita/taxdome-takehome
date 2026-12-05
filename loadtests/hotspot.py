"""Scenario `hotspot` - PRD NFR-6 hot spot: 50 concurrent clients paying from the same payer.

Load profile (set by loadtests/run.sh from the environment; defaults = the NFR-6 run):
- ``LOAD_USERS`` users (default 50), each paced with ``constant_throughput(LOAD_USER_RPS)``
  (default 4 req/s per user, 200 req/s offered). Every request locks the same payer row, so the
  service serialises them; when it cannot keep up, users simply send back to back (maximum
  contention) - the measured rate is reported, it is not a target;
- ramp / warm-up: users start over ``LOAD_RAMP_S`` (default 10 s); stats are reset when the
  ramp ends (``--reset-stats``);
- steady state: ``LOAD_DURATION_S`` (default 120 s).

Request mix: 100 % new bulk payments with a fresh Idempotency-Key from firm 5000 (seeded with
$1,000,000,000.00, so requests stay 201) to 10 distinct firms out of 20 hot payees (ids
4990..4999 and 5001..5010). Payees on both sides of the payer's id make many requests lock
overlapping sets of rows, the case where locking in request order instead of key order would
deadlock. Amounts $0.01..$100.00.

Thresholds (NFR-6): p99 <= 2 s; failures < 0.1 % (5xx including 503 lock or pool timeouts,
client timeouts). "No deadlock" and "no invariant broken" are checked after the run by
loadtests/check_invariants.sh (database log and invariants).
"""

import random
from typing import Final

from common import (
    HOT_PAYEES,
    HOT_PAYER,
    PAYMENTS_PER_REQUEST,
    Targets,
    build_body,
    new_key,
    post_bulk_payment,
    register_thresholds,
    required_float,
)
from locust import FastHttpUser, constant_throughput, task

USER_RPS: Final = required_float("LOAD_USER_RPS")
USERS: Final = required_float("LOAD_USERS")
MIN_CENTS: Final = 1
MAX_CENTS: Final = 10_000

register_thresholds(
    Targets(scenario="hotspot", p95_ms=None, p99_ms=2000, max_failure_ratio=0.001, min_rps=None),
    config={
        "users": USERS,
        "user_rps": USER_RPS,
        "offered_rps": USERS * USER_RPS,
        "payer": HOT_PAYER,
        "payees": list(HOT_PAYEES),
        "payments_per_request": PAYMENTS_PER_REQUEST,
        "amount_cents": [MIN_CENTS, MAX_CENTS],
    },
)


class HotspotUser(FastHttpUser):
    """A client of the hot payer: back-to-back bulk payments from the same firm."""

    wait_time = constant_throughput(USER_RPS)
    network_timeout = 10.0
    connection_timeout = 5.0

    @task
    def bulk_payment(self) -> None:
        """One new bulk payment from the hot payer to 10 of the hot payees."""
        payees = random.sample(HOT_PAYEES, PAYMENTS_PER_REQUEST)
        body = build_body(HOT_PAYER, payees, MIN_CENTS, MAX_CENTS)
        post_bulk_payment(self, new_key(), body, "bulk-payment hotspot")
