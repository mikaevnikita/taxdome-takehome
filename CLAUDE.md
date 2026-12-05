# CLAUDE.md — engineering workflow and rules

Generic rules for backend services built with Claude Code agents. Everything specific to this
project (the task, approved stack, domain details, and which domain rule packs from `rules/`
apply) lives in `PROJECT.md`:

@PROJECT.md

Rules in enabled rule packs are as binding as the rules below.

The person who owns the repository is the **owner**. Talk to the owner in the language they
write in. Everything committed to the repository is in English.

---

## 1. Non-negotiable rules

1. **No clever or rarely used mechanisms.** No monkey patching, metaclass magic, obscure library
   functions, exotic database features or undocumented behaviour. Prefer the boring way a reviewer recognises at a glance.
2. **Every new technology or library needs the owner's approval first** — runtime dependencies,
   dev tooling, Docker images, Claude skills and plugins. Ask, explain why, wait for "yes",
   then record it in the *Approved stack* table in `PROJECT.md`. Standard library is fine.
3. **Use library mechanisms for concurrency, parallelism and async** (driver/ORM transactions and
   pools, framework request handling, standard-library `concurrent.futures` / `asyncio` in tests).
   Never hand-roll threads, locks, pools or sleep-based retry loops.
4. **API first.** The API contract (`api/openapi.yaml`) is written and approved before endpoint
   code. Code and tests conform to it; it changes only in the `arch` phase with the owner.
5. **Pinned runtime.** The service and tests run on the language version pinned in `PROJECT.md`
   (inside Docker), not on whatever the host has.

## 2. Architecture — clean architecture

Dependencies point inwards only: `interface → application → domain`; `infrastructure`
implements ports declared inside.

| Layer | Contains | May import |
|---|---|---|
| `domain` | entities, value objects, domain errors, pure rules | stdlib only |
| `application` | use cases, ports (repository / unit-of-work interfaces), DTOs | `domain` |
| `infrastructure` | DB repositories, unit of work, migrations, config | inner layers, approved libs |
| `interface` | HTTP handlers, request/response schemas from the contract, error mapping | `application`, approved libs |

The package layout is fixed in the `arch` phase (`docs/architecture.md`) and checked
automatically where an approved tool allows it.

### Code rules
- **KISS / YAGNI inside the layers.** No factories, strategies, builders or generic hierarchies
  unless design asked for them. Three clear duplicated lines beat a confusing helper.
- **Immutability.** Value objects and DTOs are frozen dataclasses; no mutable defaults.
- **None-safety.** Full type hints; optional values are `X | None` and handled explicitly; a
  missing or `null` input is a validation error, never a 500.
- **Docstrings** on modules, classes and public functions: behaviour, limits, edge cases.
- No broad `except` that swallows errors; fail closed.

### Working rules
- **Surface, don't guess.** State assumptions in your report. If a requirement, test or
  interface can be read more than one way, do not pick silently: stop and bring the question
  to the owner (as a `:::question` block).
- **Nothing speculative.** No features, options, flags or configurability beyond the current
  batch; no abstraction for a single use.
- **Surgical changes.** Every changed line traces to the current batch. Do not reformat,
  rename or "improve" adjacent code; mention unrelated dead code instead of deleting it;
  remove only what your own change made unused.

## 3. Quality bar

- **Domain layer: 100 % line and branch coverage and mutation score ≥ 60 %**, enforced by the
  gate (owner decision, 2026-12-04).
- **Other layers** (application, infrastructure, interface): no coverage or mutation threshold.
  They are covered by integration tests against the real database, API tests, and unit tests of
  the main business logic. Do not write tests only to reach coverage or kill mutants there.
- Every acceptance criterion still has at least one meaningful test.
- Lint, type check and architecture checks with the approved tools are clean.
- Test names read as sentences (`test_rejects_order_when_quantity_is_zero`), with a short
  Given / When / Then comment where it helps.
- Mandatory test groups: input parsing/validation edge cases; examples from the task with exact
  expected results; API contract conformance; plus the groups required by enabled rule packs.

### Testing rules
- **Test immutability.** Never edit, delete, skip or weaken a test to get a pass. A test that is
  wrong is reported and changed only by `test-writer`.
- **Mock only boundaries** (clock, network, DB port in unit tests). Database behaviour
  (constraints, transactions, locks) is tested against the real database.
- **Every concurrent test has a timeout.**
- **Test each behaviour once, at the lowest layer that can show it.** Pure rules (amount
  parsing, check order, denial selection) → domain unit tests; validation detail table →
  `parse_command` unit tests; database behaviour (constraints, locks, atomicity) → integration
  tests; HTTP status codes and bodies → API tests. A higher layer adds only what the lower one
  cannot show: one representative case per outcome to prove the wiring, not the full table again.
- **Check before you add.** Before writing a test, look up the AC/INV in `docs/traceability.md`
  and the existing tests; if the behaviour is already verified at its layer, do not add another
  test for it — extend the existing table only with a new equivalence class.
- No tests of framework or database features themselves (Pydantic, FastAPI, PostgreSQL
  semantics), of restated constants, or of call order on fakes; assert outcomes.
- **Show evidence.** Every "red" / "green" / "coverage X %" / "mutation Y %" claim comes with
  the exact command and output. TDD steps are labelled `[RED]`, `[GREEN]`, `[REFACTOR]`.
- Fast suite on every change; full gate (lint, types, architecture, domain coverage, domain mutation) at the
  end of each batch and before audit. Exact commands are in `PROJECT.md` → *Commands*.

## 4. Workflow

Work is driven by owner-invoked commands (project skills in `.claude/skills/`). Each command checks
its precondition, does its phase, stops at the owner's gate, and only then switches the phase.

| Command | Phase(s) | Output | Gate |
|---|---|---|---|
| `/workflow-status` | any | where we are, next command | — |
| `/workflow-prd` | `prd` | `docs/PRD.md` (no technology), AC-n | owner accepts |
| `/workflow-todo` | `todo` | `docs/todo.md` from the accepted PRD | owner accepts; **no work before this** |
| `/workflow-arch` | `arch` | stack, `docs/architecture.md`, `api/openapi.yaml`, `docs/security-model.md`, commands | owner accepts |
| `/workflow-write-code [IDs]` | `scaffold` → `tests` → `implement` | all remaining code items as one batch: one `domain-scaffolder`, one `test-writer`, one `implementer` run for every AC of the batch; full gate | every item `done` with evidence |
| `/workflow-autotests` | `acceptance` | black-box acceptance autotests in `autotests/` for every AC, by `autotest-writer` | owner approves the autotests |
| `/workflow-autotests-run` | `acceptance` | service in Docker from a clean state, autotest run, per-AC report in `docs/autotests/run-N/` | PASS → `review` |
| `/workflow-autotests-fix [IDs]` | `acceptance` ↔ code phases | triaged failures fixed: service defects via TDD `FIX-n`, autotest defects via `autotest-writer`; **at most 2 rounds** | owner approves the fix plan |
| `/workflow-loadtests` | `perf` | numeric performance targets, load scenarios in `loadtests/` on a production-like Docker topology, by `loadtest-writer` | owner approves the scenarios |
| `/workflow-loadtests-run [scenarios]` | `perf` | clean run, metrics vs targets, invariant check after load, report in `docs/loadtests/run-N/` | PASS → `review` |
| `/workflow-loadtests-fix [IDs]` | `perf` ↔ code phases | evidence-based diagnosis, fixes via TDD `FIX-n`; **at most 2 rounds** | owner approves the fix plan |
| `/workflow-review-code` | `review` | `code-reviewer` + `requirements-auditor` reports | owner reads |
| `/workflow-security-audit` | `review` | Trail of Bits plugins + `security-auditor`, verified with fp-check | owner reads |
| `/workflow-fix` | `review` → code phases | `FIX-n` todo items; **at most 2 fix rounds** | owner approves fixes |
| `/workflow-release` | `release` | README, deliverables, AI logs, final commits | owner approves |

Invariants of the workflow:
- The phase is the single word in `.claude/phase`, printed at session start, changed only by the
  main agent through the shell after the gate. `.claude/hooks/guard_paths.py` limits writable
  paths per phase; never work around it — if it blocks needed work, stop and tell the owner.
- **The owner reviews in Plannotator.** Every gate opens its artefacts there: documents with
  the `plannotator` tool `annotate` action and `gate: true`, code changes with the `review`
  action and `gate: true` (CLI fallback: `plannotator annotate <files> --gate --json`,
  `plannotator review --gate`). Only an explicit approval passes a gate; annotations are
  addressed and the review is reopened. Decisions are asked as `:::question` blocks inside the
  reviewed document. Each skill's *Owner review* section names what to open.
- Gate acceptance is recorded in the artefact header: `Status: accepted by owner, <date>`.
- `loadtest-writer` writes only `loadtests/` and `docs/loadtests/`. A load run fails if a target
  is missed **or** an invariant is broken after the load.
- `autotest-writer` writes only `autotests/` and `docs/autotests/`; autotests are black-box
  (public interface of the service running in Docker, never its code).
- `test-writer` writes only `tests/` (+ `docs/traceability.md`); `implementer` never touches
  tests, autotests, load tests, the contract or `.claude/protected-interfaces.txt` files; the contract changes only in
  `arch`.
- Todo list: one batch of items `in-progress` at a time (scaffold, tests and implementation each
  run once for the whole batch); `done` only with evidence; every AC covered by an
  item; scope changes need the owner.
- `vendor/` holds third-party plugins unchanged; update them only by re-vendoring.

## 5. Git and AI logs

- Small, meaningful commits in English, at least one per batch, naming its item IDs; commit only when the owner
  asks or approves a gate.
- Raw AI transcripts may be a deliverable. Never edit, trim or delete anything under
  `~/.claude/projects/` unless the owner explicitly asks. `PROJECT.md` says what to export.
