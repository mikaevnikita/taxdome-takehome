---
name: workflow-todo
description: Phase todo - derive the todo list from the accepted requirements and get the owner's acceptance. No work starts before the todo list is accepted.
disable-model-invocation: true
---

Precondition: `.claude/phase` is `todo` and `docs/PRD.md` is accepted. Otherwise stop
and say what is missing.

Write `docs/todo.md`:

```markdown
Status: draft

| ID | Title | AC | Status | Evidence |
|---|---|---|---|---|
| SETUP-1 | Project setup, tooling, Docker, quality gate | SETUP | todo | |
| T-1 | ... | AC-1, AC-2 | todo | |
```

Rules:
- Items are **vertical slices** for traceability (each names its ACs and gets its own evidence);
  `/workflow-write-code` implements all remaining code items together as one batch.
- Every AC-n appears in at least one item; every item names its ACs (or `SETUP` / `FIX`).
- Order: setup first, then the core happy path, then denials and validation, then cross-cutting
  guarantees required by the rule packs, then delivery items (README, logs).
- Status values: `todo`, `in-progress`, `done`, `blocked`.

Show the list with a short AC coverage check (each AC → items). Iterate until the owner accepts.
On acceptance: set `Status: accepted by owner, <date>`, then `echo arch > .claude/phase` and point
to `/workflow-arch`. Later scope changes (add, remove, reorder) need the owner's approval.

## Owner review (Plannotator)

Open the `plannotator` tool with `{"action": "annotate", "target": "docs/todo.md", "gate": true}` (no tool: `plannotator annotate docs/todo.md --gate --json`).

The call returns at once; end your turn and wait for the decision. Approved → continue with the gate step. Annotated → address every annotation, then open the review again. Never treat a closed or dismissed session as approval.
