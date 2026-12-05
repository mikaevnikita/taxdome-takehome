---
name: workflow-autotests-run
description: Phase acceptance - start the service in Docker from a clean state, run the acceptance autotests, and record the result per AC in docs/autotests/run-N/ so failures can be fixed.
disable-model-invocation: true
---

Precondition: `.claude/phase` is `acceptance` and `autotests/` exists. Otherwise stop.

1. N = next free number in `docs/autotests/run-N/`.
2. Start from a clean state with the commands in `PROJECT.md` → *Autotests* (e.g. stop and
   remove the previous containers and volumes, build, start, wait until healthy, apply seed).
   Record the commit (`git rev-parse --short HEAD`, plus "dirty" if there are changes).
3. Run the autotests with machine-readable output (e.g. JUnit XML) into
   `docs/autotests/run-N/`. Capture service logs of the run into
   `docs/autotests/run-N/service.log`.
4. Stop the service (unless the owner wants it left running).
5. Write `docs/autotests/run-N/report.md`:
   - header: date, commit, environment, command, totals (passed / failed / errors / skipped),
     verdict PASS or FAIL;
   - per-AC table: `AC | autotests | result`;
   - one block per failure, id `AT-N-k`: test name, AC, expected vs actual (status, body, state),
     relevant service log lines, first guess of the cause (service defect / autotest defect /
     environment / requirement ambiguity), status `open`.
6. Update `docs/autotests/latest.md` with the summary and a link to the run.

Summarise for the owner. If FAIL → `/workflow-autotests-fix`. If PASS →
`echo perf > .claude/phase` and point to `/workflow-loadtests` (or `/workflow-loadtests-run` if load
tests already exist and this run checked a performance fix).

## Owner review (Plannotator)

Open `docs/autotests/run-N/report.md` with the `plannotator` tool, `{"action": "annotate",
"target": "docs/autotests/run-N/report.md"}` (feedback only, no gate). Treat annotations as the
owner's comments on the failures.
