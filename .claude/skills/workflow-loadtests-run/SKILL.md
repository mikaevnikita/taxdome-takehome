---
name: workflow-loadtests-run
description: Phase perf - run the load scenarios against the production-like Docker topology from a clean state, check invariants afterwards, and record metrics against the targets in docs/loadtests/run-N/.
argument-hint: "[scenario names]"
disable-model-invocation: true
---

Precondition: `.claude/phase` is `perf` and `loadtests/` exists. Otherwise stop.
Scenarios: `$ARGUMENTS`, or all of them.

1. N = next free number in `docs/loadtests/run-N/`.
2. Clean start with the topology from `loadtests/` (remove old containers and volumes, build,
   start, wait until healthy, seed). Record the commit, machine (CPU, RAM, OS), Docker resource
   limits, number of instances, tool and image versions.
3. Run each scenario; save the tool's raw output (summary JSON) into `docs/loadtests/run-N/`.
   During the run collect: service and database logs, error responses, deadlock / lock-timeout
   counts from the database, container CPU and memory (`docker stats` snapshots).
4. After each scenario run the invariant check; save its output.
5. Stop the topology.
6. Write `docs/loadtests/run-N/report.md`:
   - header: date, commit, environment, verdict PASS or FAIL;
   - per scenario: load profile, achieved throughput, p50 / p95 / p99 / max latency, error rate,
     each target → actual → met?, invariant check result;
   - comparison with the previous run (better / worse, %);
   - one block per problem, id `LT-N-k`: missed target or broken invariant, evidence (metrics,
     logs), first guess of the bottleneck (DB locks, missing index, pool size, N+1 queries,
     serialisation, environment limit), status `open`.
7. Update `docs/loadtests/latest.md`.

Summarise for the owner. FAIL → `/workflow-loadtests-fix`. PASS → `echo review > .claude/phase`,
point to `/workflow-review-code` and `/workflow-security-audit`.

## Owner review (Plannotator)

Open `docs/loadtests/run-N/report.md` with the `plannotator` tool, `{"action": "annotate",
"target": "docs/loadtests/run-N/report.md"}` (feedback only, no gate).
