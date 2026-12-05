---
name: workflow-review-code
description: Phase review - run the code-reviewer and requirements-auditor agents in parallel on the whole codebase and summarise their verdicts for the owner.
disable-model-invocation: true
---

Precondition: `.claude/phase` is `review` (all todo items `done`, the latest autotest run in
`docs/autotests/latest.md` passed or its failures were accepted by the owner, and so did the latest load test run in
`docs/loadtests/latest.md`). Otherwise stop.

1. N = the next free number in `docs/reviews/iteration-N/`. At most 2 fix rounds are allowed
   after the first review (CLAUDE.md section 4); if N would exceed 3, stop and ask the owner.
2. Run in parallel, giving each N:
   - `code-reviewer` → `docs/reviews/iteration-N/code-review.md`;
   - `requirements-auditor` → `docs/reviews/iteration-N/requirements.md`.
3. Read both reports. Give the owner a short summary: verdicts, blockers and majors with
   file:line, anything the two reports disagree on.
4. Next step: `/workflow-security-audit` if not yet run for this iteration; then `/workflow-fix`
   if any verdict is FAIL; otherwise `echo release > .claude/phase` and `/workflow-release`.

## Owner review (Plannotator)

Open the reports with the `plannotator` tool, `{"action": "annotate", "target": ["docs/reviews/iteration-N/code-review.md", "docs/reviews/iteration-N/requirements.md"]}` (feedback only, no gate). Treat annotations as the owner's comments on findings.

The call returns at once; end your turn and wait for the decision. Approved → continue with the gate step. Annotated → address every annotation, then open the review again. Never treat a closed or dismissed session as approval.
