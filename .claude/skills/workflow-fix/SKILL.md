---
name: workflow-fix
description: Turn the findings of the latest review iteration into FIX todo items, get the owner's approval, and implement them through the normal TDD loop. At most 2 fix rounds.
disable-model-invocation: true
---

Precondition: `.claude/phase` is `review` and the latest `docs/reviews/iteration-N/` has at least
one FAIL. If N > 2 fix rounds already happened, stop: the owner decides what to do.

1. Read all reports of iteration N. Merge duplicates. For each finding propose: fix now / accept
   and document (README "known limitations") / reject with reason.
2. Show the list to the owner. Findings that need a contract or interface change go back to
   `/workflow-arch` first.
3. Add the approved fixes to `docs/todo.md` as `FIX-n` items (with the finding IDs as evidence
   source). The todo list change needs the owner's approval.
4. `echo scaffold > .claude/phase` (or `tests` if no new interfaces are needed) and run
   `/workflow-write-code` once for all approved FIX items as one batch.
5. When all FIX items are `done`: `echo review > .claude/phase`, then run
   `/workflow-review-code` and `/workflow-security-audit` again (iteration N+1).

## Owner review (Plannotator)

Write the proposed decisions to `docs/reviews/iteration-N/fix-plan.md`, one `:::question` block per finding (fix now / accept and document / reject), and open it with the `plannotator` tool with `{"action": "annotate", "target": "docs/reviews/iteration-N/fix-plan.md", "gate": true}` (no tool: `plannotator annotate docs/reviews/iteration-N/fix-plan.md --gate --json`).

The call returns at once; end your turn and wait for the decision. Approved → continue with the gate step. Annotated → address every annotation, then open the review again. Never treat a closed or dismissed session as approval.
