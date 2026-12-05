"""Scenario `steady` - PRD NFR-6 throughput and latency, a mix close to real traffic.

Load profile (set by loadtests/run.sh from the environment; defaults = the NFR-6 run):
- ``LOAD_USERS`` users (default 600), each waiting ``poisson(LOAD_RPS / LOAD_USERS)`` between
  requests (Locust built-in: an exponentially distributed wait with mean ``LOAD_USERS /
  LOAD_RPS`` s, 2 s at the defaults), so arrivals are Poisson at about ``LOAD_RPS`` (default
  300 req/s) overall. PRD NFR-6 says requests arrive at random, independent intervals, not in
  synchronised bursts. ``constant_throughput`` was used before and is wrong here: every user
  kept the phase of its first task and Locust starts users on whole seconds, so 600 users fired
  in one burst per second (see docs/load-test.md). The wait is added after the response, so a
  user's rate is ``1 / (mean wait + mean latency)``: at the defaults a mean latency of 20 ms
  lowers the achieved rate by 1 %,
  which the 98 % rate tolerance below covers; ``hotspot`` keeps ``constant_throughput`` as the
  bursty case;
- ramp / warm-up: users start linearly over ``LOAD_RAMP_S`` (default 60 s), so the rate grows
  0 -> 300 req/s; Locust resets its stats when the ramp ends (``--reset-stats``), so the
  warm-up never counts;
- steady state: ``LOAD_DURATION_S`` (default 300 s) at the full rate; all thresholds are
  measured over this window only.

Request mix per user iteration:
- 98 %: a new bulk payment with a fresh Idempotency-Key: a random payer among the 10,000
  seeded firms pays 10 distinct random other firms $1.00..$500.00 each (stats name
  ``bulk-payment``); expected 201;
- 2 %: a client retry - the same key and the same body as one of this user's last 20 requests
  that got 201 or 422 (stats name ``bulk-payment replay``); expected the identical status and
  body, no money moved again.

Thresholds (NFR-6): p95 <= 150 ms, p99 <= 400 ms, failures < 0.1 % (5xx including 503,
timeouts, connection errors, unexpected statuses, replay mismatches), achieved rate >= 98 % of
``LOAD_RPS`` (tolerance for the random arrivals and the latency added to each user's wait).
"""

import random
from collections import deque
from typing import Final

from common import (
    FIRM_COUNT,
    PAYMENTS_PER_REQUEST,
    Response,
    Targets,
    build_body,
    new_key,
    post_bulk_payment,
    register_thresholds,
    required_float,
)
from locust import FastHttpUser, poisson, task

TARGET_RPS: Final = required_float("LOAD_RPS")
USERS: Final = required_float("LOAD_USERS")
REPLAY_SHARE: Final = 0.02
REPLAY_HISTORY: Final = 20
MIN_CENTS: Final = 100
MAX_CENTS: Final = 50_000
RPS_TOLERANCE: Final = 0.98

register_thresholds(
    Targets(
        scenario="steady",
        p95_ms=150,
        p99_ms=400,
        max_failure_ratio=0.001,
        min_rps=round(TARGET_RPS * RPS_TOLERANCE, 2),
    ),
    config={
        "target_rps": TARGET_RPS,
        "users": USERS,
        "payments_per_request": PAYMENTS_PER_REQUEST,
        "replay_share": REPLAY_SHARE,
        "amount_cents": [MIN_CENTS, MAX_CENTS],
    },
)


class SteadyUser(FastHttpUser):
    """A firm's client: mostly new bulk payments between random firms, a few retries."""

    wait_time = poisson(TARGET_RPS / USERS)
    network_timeout = 10.0
    connection_timeout = 5.0

    def on_start(self) -> None:
        """Start with an empty history of answered requests."""
        self.history: deque[tuple[str, bytes, Response]] = deque(maxlen=REPLAY_HISTORY)

    @task
    def bulk_payment(self) -> None:
        """One iteration: a retry of an earlier request (2 %) or a new bulk payment."""
        if self.history and random.random() < REPLAY_SHARE:
            key, body, first = random.choice(self.history)
            post_bulk_payment(self, key, body, "bulk-payment replay", replay_of=first)
            return
        firms = random.sample(range(1, FIRM_COUNT + 1), PAYMENTS_PER_REQUEST + 1)
        payer, payees = firms[0], firms[1:]
        body = build_body(payer, payees, MIN_CENTS, MAX_CENTS)
        key = new_key()
        response = post_bulk_payment(self, key, body, "bulk-payment")
        if response.status in {201, 422}:
            self.history.append((key, body, response))
