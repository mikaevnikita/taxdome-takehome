---
name: workflow-autotests
description: Phase acceptance - write black-box acceptance autotests in autotests/ for every acceptance criterion, run against the service in Docker. Ends when every AC has autotests and the owner approves them.
disable-model-invocation: true
---

Precondition: every todo item is `done` and `.claude/phase` is `acceptance`. If the phase is a
code phase and all items are done, `echo acceptance > .claude/phase`. Otherwise stop.

1. Check `PROJECT.md` → *Autotests*: test runner and HTTP client for the autotests (approved in
   `arch`), how the service starts in Docker, `BASE_URL`, `AUTOTEST_DB_URL`. If something is
   missing, settle it with the owner first (new libraries need approval).
2. Run the `autotest-writer` agent: autotests for every AC-n in `docs/PRD.md` (all of
   them, or only the ACs given as `$ARGUMENTS`).
3. Check `docs/autotests/traceability.md`: every AC has at least one autotest; list gaps.
4. Smoke run: start the service and run the autotests once (as in `/workflow-autotests-run`,
   without writing a run report) to make sure they execute. Failures are expected at this point
   only if the service has a real defect.

Then the owner review below. On approval, point to `/workflow-autotests-run`.

## Owner review (Plannotator)

Open the autotest changes with the `plannotator` tool, `{"action": "review", "gate": true}`
(no tool: `plannotator review --gate`). The call returns at once; end your turn and wait.
Approved → continue. Annotated → pass the annotations to `autotest-writer`, then reopen.
