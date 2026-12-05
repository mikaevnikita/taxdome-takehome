# Load tests

Locust scenarios (headless, CSV output, own container) against a production-like Docker
topology. A run fails when a performance target is missed **or** the balance check fails after
the load.

## Topology (`docker-compose.load.yml`)

nginx (`nginx:1.27-alpine`, 1 CPU, 128 MiB, round robin, published on `127.0.0.1:8090`) →
`app1`, `app2`, `app3` (1 Uvicorn worker, `DB_POOL_SIZE=10`, 1 CPU, 512 MiB each, no restart) →
PostgreSQL 17 (2 CPUs, 2 GiB, `max_connections=100`). Locust runs with 4 processes (4 CPUs, 2 GiB).
Resource limits are pinned so runs are comparable.

## Data (`seed.sql`, run by `prepare.sh`)

10,000 firms, ids 1..10000, uuid `md5('loadtest-firm-<n>')` (derived the same way in
`common.py`), $1,000,000.00 each; firm 5000, the hot-spot payer, has $1,000,000,000.00.
`firms` has no opening-balance column, so the seed copies the seeded balances once, before any
payment exists, into `loadtest.start_balances` — a load-test table in its own schema, outside the
service's tables, readable by `autotest_reader`. Repeatable: re-running the seed changes nothing.

## Scenarios and targets

Every request is `POST /v1/bulk-payments` through nginx with 10 payments and a fresh
`Idempotency-Key`. 201, 422 and 409 are expected; 5xx (including 503), timeouts (10 s),
connection errors and other statuses are failures. The ramp is excluded from the statistics
(`--reset-stats`). Targets are encoded in the scenario files; Locust exits 1 when one is missed.

| | `steady` (`steady.py`) — throughput, mixed traffic | `hotspot` (`hotspot.py`) — contention |
|---|---|---|
| Load | 600 users, Poisson arrivals at ~300 req/s; 60 s ramp, 300 s measured | 50 users, 4 req/s each (`constant_throughput`), all paying from firm 5000; 10 s ramp, 120 s measured |
| Mix | 98 % random payer → 10 random other firms, $1.00–$500.00; 2 % replays of an earlier answered request (same key and body; identical status and body expected) | 10 of 20 payees on both sides of the payer's id (ids 4990–4999, 5001–5010), $0.01–$100.00 |
| Targets | 300 req/s (≥ 98 % reached), p95 ≤ 150 ms, p99 ≤ 400 ms, failures < 0.1 % | p99 ≤ 2 s, failures < 0.1 %; no deadlock (invariant check) |

## How to run

```sh
make load-up                      # down -v, build, start, migrate, seed + start balances (prepare.sh)
make load-run SCENARIO=steady     # or SCENARIO=hotspot; exits non-zero on a missed target or invariant
make load-down                    # stop and remove containers and the volume
```

Scenarios can run one after another on the same database: the balance check always compares
with the start balances taken at the seed, over every payment since then.

Variables of `run.sh` (all optional; defaults are the full runs above):

| Variable | Default | Meaning |
|---|---|---|
| `STEADY_USERS`, `STEADY_RPS` | 600, 300 | steady users and total arrival rate |
| `STEADY_RAMP_S`, `STEADY_DURATION_S` | 60, 300 | steady ramp and measured window |
| `HOTSPOT_USERS`, `HOTSPOT_USER_RPS` | 50, 4 | hot-spot users and rate per user |
| `HOTSPOT_RAMP_S`, `HOTSPOT_DURATION_S` | 10, 120 | hot-spot ramp and measured window |
| `LOAD_PROCESSES` | 4 | Locust processes |
| `LOAD_OUT_DIR` | `loadtests/results/<scenario>-<UTC stamp>/` | output directory (git-ignored) |
| `ENV_FILE` | `scripts/local-dev.env` | compose interpolation values (LOCAL DEV ONLY) |

A short smoke run, for example:

```sh
STEADY_USERS=20 STEADY_RPS=20 STEADY_RAMP_S=5 STEADY_DURATION_S=25 \
    LOAD_OUT_DIR=loadtests/results/smoke-steady sh loadtests/run.sh steady
```

## Balance check after each run (`check_invariants.sh`, `invariants.sql`)

Run by `run.sh` after every scenario; on its own while the topology is up and idle:
`sh loadtests/check_invariants.sh <out_dir> [since_payment_request_id] [since_utc_timestamp]`.
The SQL runs as `autotest_reader` (SELECT only) and prints `<check>|<violations>`; every check
must be 0.

1. **Balance check** (`docs/architecture.md` section 10): for every firm
   `balance = start + Σ received − Σ paid` over `payments`; every firm has a start balance and
   vice versa (10,000 firms); sum of balances unchanged; no balance negative or over the limit.
2. **Structure**: no self-payment, no non-positive amount; every payment linked to a request with
   status 201 and the same payer; every 201 request has payments, their sum equals the stored
   response `total`, the response names the payer and lists exactly the linked payments (ids and
   amounts); no 422 request has payments.
3. **Client vs database** for this run: every 201 the client saw is stored as 201, every 422 as
   422; a failed request (400, 5xx) left no request row; every request stored during the run was
   sent by the client and not answered as a failure.
4. No `deadlock detected` in the database log since the run started (lock and statement
   timeouts are counted).
5. Every container (`db`, `app1..3`, `nginx`) still running.

## Output

`$LOAD_OUT_DIR`: `summary.json` (targets, measured values, verdict), Locust CSVs,
`report.html`, `locust.log`, `client/outcomes-<pid>.tsv` (key and status of every request),
`invariants.txt`, `invariants-sql.txt`, `docker-stats.txt`, `service.log`, `db.log`, `run.env`.
