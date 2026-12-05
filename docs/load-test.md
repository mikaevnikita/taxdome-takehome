# Load test

Status: run 1 failed on `steady` latency; fixed; a `steady` check run after the fixes meets the targets.

## Topology and load profile
[`loadtests/docker-compose.load.yml`](../loadtests/docker-compose.load.yml) (details in [`loadtests/README.md`](../loadtests/README.md)):
nginx 1.27 (1 CPU, round robin) → 3 app instances (1 Uvicorn worker, 1 CPU, 512 MiB, `DB_POOL_SIZE=10`) →
PostgreSQL 17 (2 CPUs, 2 GiB, `max_connections=100`); 10,000 seeded firms. Locust: headless, own container, 4 processes.
- `steady` ([`steady.py`](../loadtests/steady.py)): 600 users, ~300 req/s, 60 s ramp (not measured), 300 s measured;
  98 % new bulk payments (random payer, 10 distinct random payees, $1–$500 each), 2 % replays.
- `hotspot` ([`hotspot.py`](../loadtests/hotspot.py)): 50 users at 4 req/s each (200 req/s offered), one payer, 10 of
  20 payees with ids on both sides of the payer's id; 10 s ramp, 120 s measured.

## Targets ([PRD](PRD.md) NFR-6)
- `steady`: ≥ 294 req/s (98 % of 300, Poisson arrivals), p95 ≤ 150 ms, p99 ≤ 400 ms, 5xx + timeouts < 0.1 %.
- `hotspot`: p99 ≤ 2 s, 5xx + timeouts < 0.1 %, no deadlock.
- Both: all invariants hold after the run. 422 and 409 are not failures; 503 is.

## Run 1 (commit `57c9e8b`, Apple M4 Pro, Docker Desktop)
| Scenario | Throughput | p50 / p95 / p99 / max | Failures | Invariants | Verdict |
|---|---|---|---|---|---|
| `steady` | 300.1 req/s (90,340 requests) | 380 / **680** / **740** / 907 ms | 0 % | PASS | **FAIL** |
| `hotspot` | 200.1 req/s (24,223 requests) | 69 / 130 / 150 / 340 ms | 0 % | PASS, 0 deadlocks | PASS |

No lock timeouts or deadlocks. `steady` replays (no locks, no writes) were almost as slow (p50 340 ms).

## Causes
1. **Bursty load from the generator.** `steady` used Locust `constant_throughput` pacing, which sent about 300
   requests within ~100 ms once per second (inter-arrival CV 8.8–9.0; Poisson is 1.0). Each instance got ~100
   requests at once and needed ~700 ms to drain them. This was most of the p95.
2. **Too many threads on one CPU.** With the default 40-thread pool, CPU per request grew from 2.5 to 6.7 ms (GIL
   contention), and transactions held row locks longer. A larger DB pool made it worse.
3. **nginx / Uvicorn keep-alive race.** nginx kept idle upstream connections for 60 s, Uvicorn closes them after
   5 s; a reset plus `max_fails=1` takes an instance out for 10 s. Hidden in run 1; with smooth arrivals it pushed
   p95 to 540 ms in a diagnostic run.

Minor: a redundant payee `SELECT` under the locks and two uncacheable statements (−4 % CPU, −50 ms p95). Not causes:
the database (42 % of 2 CPUs), pool size, nginx, Locust. Fixing only 1 and 3 already gave p95 52 / p99 150 ms.

## Fixes
| Change | File |
|---|---|
| `steady` waits `poisson(rps / users)`; `hotspot` keeps `constant_throughput` as the bursty case | `loadtests/steady.py`; NFR-6 in `docs/PRD.md` |
| Upstream `keepalive_timeout 4s`, below Uvicorn's 5 s | `loadtests/nginx.conf`, `scripts/nginx.conf` |
| Thread pool limited to 4 threads per instance (`THREAD_POOL_TOKENS`) | `src/firm_payments/interface/routes.py` |
| Payee ids taken from the lock result, no second `SELECT`; key claim and balance update cacheable | `src/firm_payments/infrastructure/repositories.py` |

## Rerun and invariants
`steady` check run after the fixes: **298.7 req/s, p95 9 ms, p99 40 ms, 0 failures, invariants PASS** (all targets
met). `hotspot` was not rerun; its run 1 result stands. `make load-run` ends with [`check_invariants.sh`](../loadtests/check_invariants.sh): the service's reconciliation
(balance = opening + entries per firm, each bulk payment sums to zero, total conserved), [`invariants.sql`](../loadtests/invariants.sql)
as a read-only role (no partial writes, client outcomes match the database), no deadlock logged, all services up;
it passed after every run above.

## Reproduce
```sh
make load-up                    # clean volume, build, migrate, seed 10,000 firms
make load-run SCENARIO=steady   # or SCENARIO=hotspot; non-zero exit on a missed target or broken invariant
make load-down
```
