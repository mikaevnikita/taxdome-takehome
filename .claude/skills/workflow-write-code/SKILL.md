---
name: workflow-write-code
description: Implement all remaining code todo items (or the IDs given as arguments) as one batch in TDD with three subagents - one domain-scaffolder run, one test-writer run, one implementer run for every AC of the batch - then run the full gate and update the todo list.
argument-hint: "[todo item IDs]"
disable-model-invocation: true
---

Precondition: design accepted; `.claude/phase` is `scaffold`, `tests` or `implement`. Otherwise
stop.

Batch: the IDs in `$ARGUMENTS` if given; else the items already `in-progress`; else every code
item in `docs/todo.md` that is `todo` (`T-n` and `FIX-n`; not `ACC-n`, `PERF-n`, `DOC-n`, which
have their own commands). Mark every item of the batch `in-progress` (only one batch at a time).
Collect the batch's ACs: the union of the AC columns of its items.

You are the orchestrator: subagents do the writing; you switch phases, check results and report.
Each phase runs **once for the whole batch**, never item by item. Give each subagent the list of
item IDs, all their ACs and the relevant design sections.

1. **Scaffold** — `echo scaffold > .claude/phase`; run the `domain-scaffolder` agent once for
   all ACs of the batch. Check its output against `docs/architecture.md`. Append the interface
   files it lists to `.claude/protected-interfaces.txt` (via the shell). Skip this step only if
   the batch needs no new interfaces (say so).
2. **Tests (RED)** — `echo tests > .claude/phase`; run the `test-writer` agent once for all ACs
   of the batch. Check that every AC of the batch has a test and the suite is red for the right
   reason (`NotImplementedError` or assertion, not import errors). Show the command and output.
3. **Implement (GREEN, REFACTOR)** — `echo implement > .claude/phase`; run the `implementer`
   agent once for the whole batch. If it reports a wrong test or a missing interface, stop and
   bring it to the owner: a test fix goes back to step 2; an interface or contract change goes
   back to `/workflow-arch`.
4. **Gate** — run the full gate from `PROJECT.md` → *Commands* yourself and show the output
   (tests, 100 % domain coverage, lint, types, architecture contracts; domain mutation ≥ 60 %
   when the batch touches the domain).
5. **Close** — mark every item of the batch `done` in `docs/todo.md` with its own evidence (its
   ACs, test names, gate summary, commit). Propose a commit message naming the item IDs; commit
   if the owner agrees.

Then stop and show the owner: what was done per item, evidence, what comes next. When all code
items are `done`: `echo acceptance > .claude/phase` and point to `/workflow-autotests` (or back
to `/workflow-autotests-fix` / `/workflow-fix` if the batch was FIX items).

## Owner review (Plannotator)

Before marking the batch `done`, open its changes with the `plannotator` tool with `{"action": "review", "gate": true}` (no tool: `plannotator review --gate`) — one review for the whole batch. The owner's approval closes every item of the batch; annotations go back to the right agent (tests → `test-writer`, code → `implementer`).

The call returns at once; end your turn and wait for the decision. Approved → continue with the gate step. Annotated → address every annotation, then open the review again. Never treat a closed or dismissed session as approval.
