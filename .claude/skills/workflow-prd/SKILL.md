---
name: workflow-prd
description: Phase prd - work out the product requirements document with the owner, without technical decisions. Ends when the owner accepts docs/PRD.md.
disable-model-invocation: true
---

Precondition: `.claude/phase` is `prd`. If not, say which phase we are in and stop.

Goal: `docs/PRD.md` — **what** the system must do and **why**, not how. No frameworks,
libraries, schemas, endpoints or code here.

Steps:

1. Read `PROJECT.md` and the task file it names. Summarise the business context in a few lines.
2. List what is unclear or left open by the task. Ask the owner, grouped and numbered, with your
   recommended answer for each. Do not invent answers silently.
3. Write `docs/PRD.md` with:
   - context and goals; actors; out of scope;
   - functional requirements `FR-n` (business rules, success and failure outcomes);
   - non-functional requirements `NFR-n` (concurrency across instances, consistency, limits,
     performance, operability) — still without technology choices. Performance NFRs have
     numbers: throughput, latency percentiles, error rate, data volume, number of instances
     (if the task gives none, propose values as assumptions for the owner to accept);
   - assumptions `A-n` (including what the task leaves out, e.g. authentication, idempotency)
     with their risk;
   - acceptance criteria `AC-n`, each testable, Given / When / Then, linked to FR/NFR;
   - open questions (must be empty before acceptance).
4. Walk the owner through it; iterate until they accept.
5. On acceptance: add `Status: accepted by owner, <date>` at the top, commit if the owner wants,
   then `echo todo > .claude/phase` and tell the owner the next command is `/workflow-todo`.

## Owner review (Plannotator)

Open the `plannotator` tool with `{"action": "annotate", "target": "docs/PRD.md", "gate": true}` (no tool: `plannotator annotate docs/PRD.md --gate --json`). Put open questions into the document as `:::question` blocks.

The call returns at once; end your turn and wait for the decision. Approved → continue with the gate step. Annotated → address every annotation, then open the review again. Never treat a closed or dismissed session as approval.
