---
name: workflow-loadtests
description: Phase perf - define performance targets if missing and write load test scenarios in loadtests/ against a production-like Docker topology. Ends when the owner approves the scenarios.
disable-model-invocation: true
---

Precondition: `.claude/phase` is `perf` (the latest autotest run passed). Otherwise stop.

1. **Targets.** Check that `docs/PRD.md` has performance NFRs with numbers: throughput
   (requests/s), latency percentiles (p95, p99), error rate, data volume, number of service
   instances. If they are missing or vague, propose concrete values with reasoning and get the
   owner's approval; record them in `docs/PRD.md` (owner-approved change).
2. **Setup.** Check `PROJECT.md` → *Load tests*: load tool (approved in `arch`, e.g. k6 or Locust
   via Docker), topology, machine limits, commands. Settle anything missing with the owner.
3. Run the `loadtest-writer` agent.
4. Smoke run: a short low-load run of every scenario plus the invariant check, to prove the
   scenarios work. No report yet.

## Owner review (Plannotator)

Open the load test changes with the `plannotator` tool, `{"action": "review", "gate": true}`
(no tool: `plannotator review --gate`). End your turn and wait. Approved → point to
`/workflow-loadtests-run`. Annotated → pass the annotations to `loadtest-writer`, then reopen.
