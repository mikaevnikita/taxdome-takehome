---
name: workflow-security-audit
description: Phase review - security review of the codebase with the vendored Trail of Bits plugins (insecure-defaults, sharp-edges, static-analysis, fp-check) plus the security-auditor agent for the project's own rules, invariants and edge-case tests.
disable-model-invocation: true
---

Precondition: `.claude/phase` is `review`. Otherwise stop. N = the current review iteration
(same N as `/workflow-review-code`). The code under review is the production package (`src/`);
record the exact scope in the report.

Run, collecting every result as a **candidate** (`C-1`, `C-2`, ...) in
`docs/reviews/iteration-N/security-candidates.md`:

1. `/insecure-defaults:audit` on the scope — configuration defaults, credentials, fail-open paths.
2. `/static-analysis:semgrep-scan` with
   `{"target": "<abs path of src>", "mode": "important-only", "out": "<abs path>/docs/reviews/iteration-N/semgrep"}`.
   If Semgrep cannot run, record a coverage gap.
3. The `sharp-edges` skill on the scope — error-prone API and configuration choices.
4. The `security-auditor` agent (give it N) — compliance with CLAUDE.md and the enabled rule packs,
   every invariant in
   `docs/security-model.md`, and the edge-case → test table.

Then verify every candidate with the `fp-check` skill and keep only true positives; list the
others with the reason they were dismissed.

Write `docs/reviews/iteration-N/security.md`: scope and coverage (what ran, what could not),
findings (severity, location, explanation, recommended fix), invariants table, edge-case table,
dismissed candidates, verdict PASS or FAIL. Summarise it for the owner and point to
`/workflow-fix` if the verdict is FAIL.

## Owner review (Plannotator)

Open the report with the `plannotator` tool, `{"action": "annotate", "target": "docs/reviews/iteration-N/security.md"}` (feedback only, no gate).

The call returns at once; end your turn and wait for the decision. Approved → continue with the gate step. Annotated → address every annotation, then open the review again. Never treat a closed or dismissed session as approval.
