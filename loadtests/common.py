"""Shared pieces of the load scenarios (loadtests/steady.py, loadtests/hotspot.py).

- The seeded firms (loadtests/seed.sql): firm ``n`` in 1..10000 has uuid
  ``md5("loadtest-firm-<n>")`` read as a UUID, so no database access is needed here.
- ``post_bulk_payment`` sends one request and classifies the response: 201, 422 and 409 are
  expected outcomes (PRD NFR-6: "422 and 409 are not failures"); every other status (400, 5xx
  including 503 ``service_busy``) and every timeout or connection error is a failure.
- The outcome of every request sent with a fresh key is kept per process and written at the
  end of the test to ``<LOAD_CLIENT_DIR>/outcomes-<pid>.tsv`` (``key<TAB>status``); the
  invariant check compares it with the database (a 201 must be committed; a 5xx or 4xx other
  than 422 must have left nothing). Status ``0`` = timeout or connection error, ``-1`` = still
  in flight when the test stopped; both are ambiguous and only counted.
- ``register_thresholds`` encodes the NFR-6 targets: when Locust quits, the aggregated stats
  are compared with the targets, a ``summary.json`` is written to ``LOAD_OUT_DIR`` and the
  process exit code is set to 1 if any target is missed.
"""

import hashlib
import json
import logging
import os
import random
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Final

from locust import FastHttpUser, events
from locust.env import Environment
from locust.runners import WorkerRunner

logger = logging.getLogger("loadtests")

ENDPOINT: Final = "/v1/bulk-payments"
FIRM_COUNT: Final = 10_000
"""Number of seeded firms (PRD NFR-6); ids 1..FIRM_COUNT."""
HOT_PAYER: Final = 5_000
"""The hot-spot payer (seeded with $1,000,000,000.00)."""
HOT_PAYEES: Final = (*range(4_990, 5_000), *range(5_001, 5_011))
"""The 20 hot-spot payees, ids on both sides of the payer, so lock sets overlap in both orders."""
PAYMENTS_PER_REQUEST: Final = 10
"""PRD NFR-6: 10 payments per request."""

EXPECTED_STATUSES: Final = frozenset({201, 409, 422})
"""Not failures (PRD NFR-6). Everything else is."""
STATUS_IN_FLIGHT: Final = -1
"""Recorded before sending; replaced by the real status (0 = timeout / connection error)."""

OUT_DIR: Final = Path(os.environ.get("LOAD_OUT_DIR", "/out"))
CLIENT_DIR: Final = OUT_DIR / "client"

DESCRIPTIONS: Final = (
    "Overflow returns, batch {n}",
    "Amended returns, batch {n}",
    "Bookkeeping cleanup, {n} clients",
    "Referral fee, {n} clients",
    "Payroll filings, quarter {n}",
    "Sales tax review, {n} entities",
)

_outcomes: dict[str, int] = {}
"""Outcome per fresh idempotency key sent by this process (written at test stop)."""


def firm_uuid(number: int) -> str:
    """Uuid of seeded firm ``number`` (same derivation as loadtests/seed.sql)."""
    digest = hashlib.md5(f"loadtest-firm-{number}".encode(), usedforsecurity=False).hexdigest()
    return str(uuid.UUID(hex=digest))


FIRM_UUIDS: Final = ("", *(firm_uuid(n) for n in range(1, FIRM_COUNT + 1)))
"""``FIRM_UUIDS[n]`` is the uuid of firm ``n``; index 0 is unused."""


def format_cents(cents: int) -> str:
    """Contract input amount: dollars with two decimals, e.g. 120075 -> "1200.75"."""
    return f"{cents // 100}.{cents % 100:02d}"


def build_body(payer: int, payees: list[int], min_cents: int, max_cents: int) -> bytes:
    """JSON body of a bulk payment from ``payer`` with one payment per payee.

    Amounts are uniform in ``min_cents..max_cents``; descriptions vary.
    """
    payments = [
        {
            "amount": format_cents(random.randint(min_cents, max_cents)),
            "payee_firm_uuid": FIRM_UUIDS[payee],
            "description": random.choice(DESCRIPTIONS).format(n=random.randint(1, 99)),
        }
        for payee in payees
    ]
    return json.dumps({"payer_firm_uuid": FIRM_UUIDS[payer], "payments": payments}).encode()


def new_key() -> str:
    """A fresh Idempotency-Key (a UUID, as a client would generate)."""
    return str(uuid.uuid4())


def _error_code(content: bytes | None) -> str:
    """The contract error code of a response body, or a placeholder when there is none."""
    if not content:
        return "no body"
    try:
        data = json.loads(content)
    except ValueError:
        return "not JSON"
    error = data.get("error") if isinstance(data, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return str(code) if code is not None else "no error code"


@dataclass(frozen=True, slots=True)
class Response:
    """What a scenario needs from a response: status (0 = no response) and parsed body."""

    status: int
    body: Any


def post_bulk_payment(
    user: FastHttpUser, key: str, body: bytes, name: str, *, replay_of: Response | None = None
) -> Response:
    """POST one bulk payment and record it in Locust's stats under ``name``.

    A fresh key (``replay_of`` is None) is recorded in the per-process outcome table. For a
    replay, the response must equal ``replay_of`` (same status and same body, FR-12), otherwise
    the request is a failure.
    """
    if replay_of is None:
        _outcomes[key] = STATUS_IN_FLIGHT
    headers = {"Content-Type": "application/json", "Idempotency-Key": key}
    with user.client.post(
        ENDPOINT, data=body, headers=headers, name=name, catch_response=True
    ) as response:
        status = response.status_code or 0
        content = response.content
        parsed = json.loads(content) if status in EXPECTED_STATUSES and content else None
        if status not in EXPECTED_STATUSES:
            response.failure(f"status {status}: {_error_code(content)}")
        elif replay_of is not None and (status, parsed) != (replay_of.status, replay_of.body):
            response.failure(f"replay differs: first {replay_of.status}, replay {status}")
        else:
            response.success()
    if replay_of is None:
        _outcomes[key] = status
    return Response(status=status, body=parsed)


@events.test_stop.add_listener
def _write_outcomes(**_kwargs: Any) -> None:
    """Write this process's outcome table (only processes that ran users have entries)."""
    if not _outcomes:
        return
    CLIENT_DIR.mkdir(parents=True, exist_ok=True)
    path = CLIENT_DIR / f"outcomes-{os.getpid()}.tsv"
    with path.open("w", encoding="utf-8") as file:
        file.writelines(f"{key}\t{status}\n" for key, status in _outcomes.items())
    logger.info("wrote %d client outcomes to %s", len(_outcomes), path)


@dataclass(frozen=True, slots=True)
class Targets:
    """NFR-6 targets of one scenario; ``None`` = not a target of this scenario."""

    scenario: str
    p95_ms: float | None
    p99_ms: float
    max_failure_ratio: float
    """Failures (5xx, timeouts, connection errors, unexpected statuses) must stay below this."""
    min_rps: float | None
    """Achieved requests/s over the measured (steady-state) window must reach this."""


def register_thresholds(targets: Targets, config: dict[str, Any]) -> None:
    """When Locust quits, check the aggregated stats against ``targets`` (master or local only).

    Writes ``LOAD_OUT_DIR/summary.json`` (``config``, measured values, each check) and sets the
    exit code: 0 when every target is met, 1 otherwise. Locust's own failure exit code is
    replaced by this verdict (run.sh passes ``--exit-code-on-error 0``).
    """

    @events.quitting.add_listener
    def _check(environment: Environment, **_kwargs: Any) -> None:
        if isinstance(environment.runner, WorkerRunner):
            return  # workers hold no aggregated stats
        total = environment.stats.total
        measured = {
            "requests": total.num_requests,
            "failures": total.num_failures,
            "failure_ratio": total.fail_ratio,
            "rps": total.total_rps,
            "p50_ms": total.get_response_time_percentile(0.50),
            "p95_ms": total.get_response_time_percentile(0.95),
            "p99_ms": total.get_response_time_percentile(0.99),
            "max_ms": total.max_response_time,
        }
        checks: list[dict[str, Any]] = [
            {"target": "requests > 0", "actual": total.num_requests, "met": total.num_requests > 0},
            {
                "target": f"failure ratio < {targets.max_failure_ratio}",
                "actual": total.fail_ratio,
                "met": total.fail_ratio < targets.max_failure_ratio,
            },
            {
                "target": f"p99 <= {targets.p99_ms} ms",
                "actual": measured["p99_ms"],
                "met": measured["p99_ms"] <= targets.p99_ms,
            },
        ]
        if targets.p95_ms is not None:
            checks.append(
                {
                    "target": f"p95 <= {targets.p95_ms} ms",
                    "actual": measured["p95_ms"],
                    "met": measured["p95_ms"] <= targets.p95_ms,
                }
            )
        if targets.min_rps is not None:
            checks.append(
                {
                    "target": f"rps >= {targets.min_rps}",
                    "actual": total.total_rps,
                    "met": total.total_rps >= targets.min_rps,
                }
            )
        passed = all(check["met"] for check in checks)
        summary = {
            "targets": asdict(targets),
            "config": config,
            "measured": measured,
            "checks": checks,
            "verdict": "PASS" if passed else "FAIL",
        }
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        for check in checks:
            logger.info(
                "threshold %-28s actual %-12s %s",
                check["target"],
                check["actual"],
                "met" if check["met"] else "MISSED",
            )
        logger.info("thresholds %s: %s", targets.scenario, summary["verdict"])
        environment.process_exit_code = 0 if passed else 1


def required_float(name: str) -> float:
    """A positive number from the environment (set by run.sh); fails fast when missing."""
    value = float(os.environ[name])
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value
