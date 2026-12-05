---
name: workflow-loadtests-fix
description: Phase perf - find the cause of missed performance targets or broken invariants under load, agree the fix with the owner, implement it through the normal TDD loop, and rerun.
argument-hint: "[problem IDs, e.g. LT-2-1]"
disable-model-invocation: true
---

Precondition: `.claude/phase` is `perf` and the latest `docs/loadtests/run-N/report.md` has open
problems. Work on `$ARGUMENTS` or on all open ones.

1. **Diagnose** with evidence, not guesses: database query plans (`EXPLAIN ANALYZE` of the hot
   queries), lock waits, pool saturation, slow-query logs, profiler output of one instance under
   load, a rerun of a single scenario with a changed parameter. Classify each problem:
   - **service defect** — correctness broken under load (invariant check failed);
   - **performance defect** — targets missed because of the service (query, index, pool,
     transaction scope, serialisation);
   - **load test defect** — scenario, seed or thresholds wrong;
   - **environment limit** — the machine or topology cannot reach the target;
   - **target question** — the target itself is unrealistic or unclear.
2. Write `docs/loadtests/run-N/fix-plan.md`: one `:::question` block per problem with the
   evidence, the proposed change, its expected effect and its risk (recommended answer marked).
3. **Owner decision** — review below. Nothing changes before approval.
4. **Fix**, one problem at a time:
   - service or performance defect → `FIX-n` item in `docs/todo.md` referencing `LT-N-k`, run all such FIX
     items together as one `/workflow-write-code FIX-1 FIX-2 …` (a correctness defect first gets a reproducing test; a
     performance change keeps all tests green and must not break CLAUDE.md rules — e.g. no
     in-process caches of shared state); afterwards `echo perf > .claude/phase`;
   - load test defect → `loadtest-writer`;
   - environment limit or target question → the owner decides; a target change is an
     owner-approved edit of `docs/PRD.md`.
5. Mark each problem `fixed (how, commit)` or `accepted (why)`. Because fixes touch code, first
   `echo acceptance > .claude/phase` and run `/workflow-autotests-run` (its PASS returns the phase
   to `perf`), then `/workflow-loadtests-run` and compare with the previous run. At most 2 fix
   rounds; then the owner decides.

## Owner review (Plannotator)

Open `docs/loadtests/run-N/fix-plan.md` with the `plannotator` tool, `{"action": "annotate",
"target": "docs/loadtests/run-N/fix-plan.md", "gate": true}` (no tool:
`plannotator annotate docs/loadtests/run-N/fix-plan.md --gate --json`). End your turn and wait.
Approved → fix as decided. Annotated → update the plan and reopen.
