---
name: workflow-autotests-fix
description: Phase acceptance - triage the failures of the latest autotest run with the owner and fix them through the right path (service defect via TDD, autotest defect via autotest-writer, ambiguity via the requirements), then rerun.
argument-hint: "[failure IDs, e.g. AT-2-1 AT-2-3]"
disable-model-invocation: true
---

Precondition: `.claude/phase` is `acceptance` and the latest `docs/autotests/run-N/report.md`
has open failures. Work on the failures in `$ARGUMENTS`, or on all open ones.

1. **Triage.** For each failure, read the test, the AC, the expected and actual result and the
   service log; decide the cause:
   - **service defect** — the service breaks the AC;
   - **autotest defect** — the test is wrong (wrong expectation, flaky setup, order dependence);
   - **environment** — Docker, seed or configuration of the run;
   - **requirement ambiguity** — the AC can be read both ways.
   Write `docs/autotests/run-N/fix-plan.md`: one `:::question` block per failure with the cause,
   the evidence and the proposed path (recommended answer marked).
2. **Owner decision** — review below. Nothing is changed before approval.
3. **Fix**, one failure at a time:
   - service defect → add a `FIX-n` item to `docs/todo.md` referencing `AT-N-k`, then the normal
     TDD loop: `test-writer` first adds a unit/integration test that reproduces the defect
     (red), then `implementer` fixes it — run all service-defect FIX items together as one `/workflow-write-code FIX-1 FIX-2 …`; afterwards
     `echo acceptance > .claude/phase`;
   - autotest defect → `autotest-writer` fixes the test; the reason goes into the report;
   - environment → fix the run setup (Docker / seed changes are build files: do them in the
     `implement` phase through `implementer`);
   - requirement ambiguity → the owner decides; requirement change means updating
     `docs/PRD.md` (owner-approved), then tests and code as needed.
4. Mark each failure in the report `fixed (how, commit)` or `accepted (why)`.
5. Run `/workflow-autotests-run` again. At most 2 fix rounds per stage; then the owner decides.

## Owner review (Plannotator)

Open `docs/autotests/run-N/fix-plan.md` with the `plannotator` tool, `{"action": "annotate",
"target": "docs/autotests/run-N/fix-plan.md", "gate": true}` (no tool:
`plannotator annotate docs/autotests/run-N/fix-plan.md --gate --json`). End your turn and wait.
Approved → fix as decided. Annotated → update the plan and reopen.
