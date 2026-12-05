---
name: workflow-arch
description: Phase arch - decide stack, architecture, domain model, interfaces, database schema, OpenAPI contract, security model and commands with the owner. Ends when the owner accepts the design.
disable-model-invocation: true
---

Precondition: `.claude/phase` is `arch`; requirements and todo list are accepted. Otherwise stop.

Read CLAUDE.md (all rules apply to the design), `PROJECT.md`, `docs/PRD.md`,
`docs/todo.md`.

Work through these with the owner, one topic at a time, giving a recommendation and the main
alternative for each decision:

1. **Stack** — framework, DB driver/ORM, migrations, test runner, coverage, mutation tool, any
   other library. Each new item needs explicit approval (CLAUDE.md rule 2); record it in
   `PROJECT.md` → *Approved stack*. Prefer common, well-maintained libraries.
2. **Architecture** — package layout per clean architecture, the import-linter contracts.
3. **Domain** — entities, value objects, domain errors, invariants.
4. **Interfaces** — ports, use cases and their DTOs, unit of work.
5. **Database** — DDL: types, keys, foreign keys, CHECK constraints, tables required by the
   enabled rule packs, migrations, seed data.
6. **Consistency** — transaction boundaries and, if `db-concurrency` is enabled, the exact
   order of operations and the locking query.
7. **API contract** — `api/openapi.yaml`: endpoints, schemas, limits, status codes, error body.
8. **Security model** — `docs/security-model.md`: trust boundaries, inputs, invariants `INV-n`
   with the code / constraint / test that enforces each, accepted assumptions.
9. **Commands** — `PROJECT.md` → *Commands*: fast suite, full gate, mutation, start, example
   request.
10. **Autotests** — `PROJECT.md` → *Autotests*: runner and HTTP client for black-box autotests,
    how the service starts in Docker from a clean state, `BASE_URL`, `AUTOTEST_DB_URL`.
11. **Load tests** — `PROJECT.md` → *Load tests*: load tool, production-like topology
    (instances, load balancer, resource limits), how performance targets are measured.

Write `docs/architecture.md` (and ADRs in `docs/adr/` for notable choices). If design reveals
technical work missing from the todo list (e.g. migrations, seed), propose the change; edit
`docs/todo.md` only after the owner agrees.

On acceptance: `Status: accepted by owner, <date>` in `docs/architecture.md`, commit if the owner
wants, `echo scaffold > .claude/phase`, point to `/workflow-write-code`.

## Owner review (Plannotator)

Open the design as one review: the `plannotator` tool with `{"action": "annotate", "target": ["docs/architecture.md", "api/openapi.yaml", "docs/security-model.md"], "gate": true}` (no tool: `plannotator annotate docs/architecture.md api/openapi.yaml docs/security-model.md --gate --json`). Ask each pending decision as a `:::question` block in `docs/architecture.md`.

The call returns at once; end your turn and wait for the decision. Approved → continue with the gate step. Annotated → address every annotation, then open the review again. Never treat a closed or dismissed session as approval.
