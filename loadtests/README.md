# Load tests

Locust scenarios (headless, CSV output, own container) for the performance targets of PRD
NFR-6 ([`docs/PRD.md`](../docs/PRD.md)). A run fails when a target is missed **or** an invariant
is broken after the load. Results: [`docs/load-test.md`](../docs/load-test.md).

## Topology (`docker-compose.load.yml`)

nginx (`nginx:1.27-alpine`, 1 CPU, 128 MiB, round robin, published on `127.0.0.1:8090`) →
`app1`, `app2`, `app3` (1 Uvicorn worker, `DB_POOL_SIZE=10`, 1 CPU, 512 MiB each, no restart) →
PostgreSQL 17 (2 CPUs, 2 GiB, `max_connections=100`). Locust runs with 4 processes (4 CPUs, 2 GiB).
`seed.sql` loads 10,000 firms with $1,000,000.00 each; firm 5000, the hot-spot payer, has $1,000,000,000.00.

## Scenarios

Every request is `POST /v1/bulk-payments` through nginx with 10 payments and a fresh
`Idempotency-Key`. 201, 422 and 409 are expected; 5xx (including 503), timeouts (10 s),
connection errors and other statuses are failures. The ramp is excluded from the statistics.

| | `steady` (`steady.py`) | `hotspot` (`hotspot.py`) |
|---|---|---|
| Load | 600 users, Poisson arrivals at ~300 req/s; 60 s ramp, 300 s measured | 50 users, 4 req/s each, all paying from firm 5000; 10 s ramp, 120 s measured |
| Mix | 98 % random payer → 10 random firms, $1.00–$500.00; 2 % replays (identical answer expected) | 10 of 20 payees on both sides of the payer's id, $0.01–$100.00 |
| Targets | p95 ≤ 150 ms, p99 ≤ 400 ms, failures < 0.1 %, rate ≥ 98 % of 300 req/s | p99 ≤ 2 s, failures < 0.1 %, no deadlock |

## How to run

```sh
make load-up                      # down -v, build, start, migrate and seed (prepare.sh)
make load-run SCENARIO=steady     # or SCENARIO=hotspot; exits non-zero on a missed target
make load-down                    # stop and remove containers and the volume
```

After each scenario `run.sh` runs `check_invariants.sh`: the service's reconciliation, the
SELECT-only checks of `invariants.sql` (balances in range, no partial writes, double entry,
idempotency outcomes match what the client saw), no `deadlock detected` in the database log,
and every container still running. Output goes to `$LOAD_OUT_DIR` (default
`docs/loadtests/results/<scenario>-<UTC stamp>/`): `summary.json` with the verdict, Locust CSVs
and `report.html`, `invariants.txt`, `docker-stats.txt`, service and database logs.
