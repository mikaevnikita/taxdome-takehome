# Firm Payments: bulk payment service

A web service that lets one accounting firm pay several other firms in a single, all-or-nothing
request (`POST /v1/bulk-payments`, contract in [`api/openapi.yaml`](api/openapi.yaml)). It runs as
several load-balanced instances over one PostgreSQL database and records every money movement in
an append-only double-entry ledger. The task is in [`docs/REQ.md`](docs/REQ.md).

## TL;DR for reviewers

```bash
git clone <this repo> taxdome && cd taxdome
make up        # PostgreSQL 17 + the service in Docker, migrations, sample firms (make seed)
make sample    # POST the sample request from the task -> 201
make reconcile # every balance == opening balance + its ledger entries -> exit 0
make gate      # ruff, format, mypy --strict, import-linter, tests, 100 % domain coverage, pip-audit
```

Needs Docker with Compose v2, `make`, `curl`, `uuidgen`; nothing runs on the host Python. Stack:
Python 3.13 (pinned by the image), FastAPI + Uvicorn, Pydantic v2 (strict), SQLAlchemy 2.0 Core +
psycopg 3, PostgreSQL 17, Alembic, uv; pytest, mutmut, Locust + nginx, ruff, mypy, import-linter, pip-audit.

**Two things that differ from the task's example:**

- **`Idempotency-Key` is mandatory.** The task's example request without this header gets **400**.
  This is intentional: a retried payment must not move money twice
  ([ADR 0003](docs/adr/0003-mandatory-idempotency-key.md)). `make sample` sends:
  ```bash
  curl -sS -X POST localhost:8000/v1/bulk-payments -H 'Content-Type: application/json' \
    -H "Idempotency-Key: $(uuidgen)" --data @scripts/sample_request.json
  ```
- **Seed with `make seed`** (part of `make up`). The task's SQL does not run as-is on this schema:
  `id` is an identity column, and `opening_balance_cents` exists for reconciliation.
  [`scripts/seed_sample.sql`](scripts/seed_sample.sql) holds the same three firms.

After `make sample` the balances are exactly the ones from the task: Pinecrest $36,748.75,
Lopez $1,700.75, Nair $14,050.50. Responses: **201** accepted (sent after commit); **422** denied
as a whole (insufficient funds, unknown firm, payment to oneself, payee over the balance limit);
**400** invalid input or header; **409** key reused with another body; **503** + `Retry-After` on a
lock or pool timeout (rolled back, safe to retry with the same key). Errors share one body,
`{"error": {"code", "message", "details"}}`, without stack traces, SQL or driver text.
`GET /health` answers 200, or 503 when the database or the pool is unavailable.

## Approach

A concurrency bug here can debit twice or push a balance below zero, so I put consistency and
strict validation ahead of prototype speed. Details: [`docs/architecture.md`](docs/architecture.md);
clean architecture layers under `src/firm_payments/` are enforced by import-linter.

- **Concurrency is handled by the database**, not in-process locks (there are several instances):
  one request is one READ COMMITTED transaction with explicit row locks
  ([ADR 0001](docs/adr/0001-locking-and-transaction-order.md)), opened after parsing and
  validation. Claim the idempotency key → lock payer and payees in one statement
  (`… WHERE uuid IN (…) ORDER BY id FOR UPDATE`) → decide on the locked rows → write →
  store the outcome → commit. Ascending-id locking means A→B and B→A cannot deadlock; lock,
  statement and pool timeouts (2 s / 5 s / 2 s) turn contention into 503 with nothing changed.
- **Money** is integer cents (`BIGINT`), never `float` or `Decimal`, parsed strictly from strings
  (`^(0|[1-9][0-9]*)(\.[0-9]{1,2})?$`, ASCII only) and bounded so no sum can overflow. `CHECK`
  constraints repeat the rules: balance 0 to 9·10¹⁸ cents, amount 1 cent to $1 billion,
  `payer <> payee`, description length.
- **Double-entry ledger** ([ADR 0002](docs/adr/0002-ledger-schema.md)): each `bulk_payments` row is
  a ledger transaction with one payer debit and one credit per payment. Append-only twice over: a
  trigger rejects `UPDATE`/`DELETE`, and the service account has only `SELECT`, `INSERT`.
- **Idempotency:** same key and body replays the stored outcome (201 or 422) without moving money;
  another body is 409; concurrent requests with one key move money once.

**Invariants**, checked by tests and by `make reconcile`: no balance below zero or above the
limit; a request is all or nothing; the entries of each bulk payment sum to zero; every firm's
balance equals its opening balance plus its ledger entries, so the sum of balances is conserved;
ledger rows are never updated or deleted.

## How to verify

| What | Command | Result at the last run |
|---|---|---|
| Full gate: lint, format, types, layers, unit + integration + API tests on real PostgreSQL, coverage, pip-audit | `make gate` | 460 passed, domain coverage 100 % |
| Mutation testing of the domain | `make mutation` | 99.1 % (105 of 106 mutants) killed (threshold 60 %) |
| Black-box autotests: 2 instances behind nginx, clean DB | `make autotest-up && make autotest && make autotest-down` | 24 of 24 passed ([`autotests/README.md`](autotests/README.md)) |
| Load tests: 3 instances behind nginx, 10,000 firms | `make load-up && make load-run SCENARIO=steady` (or `hotspot`), then `make load-down` | Run 1: `hotspot` PASS, `steady` FAIL (p95 680 ms vs 150 ms). After the fixes `steady`: 298.7 req/s, p95 9 ms, p99 40 ms, 0 failures, invariants PASS ([`docs/load-test.md`](docs/load-test.md), [`loadtests/README.md`](loadtests/README.md)) |
| Reconciliation | `make reconcile` | exit 0 |

Each behaviour is tested once, at the lowest layer that can show it (`make test` runs the suite
without the other checks). Concurrent tests, each with a timeout, cover 50 requests competing for
one balance, opposite-direction payments (no deadlock) and parallel requests with one key.

## Assumptions

The full list with risks is in [`docs/PRD.md`](docs/PRD.md) §6. The ones that matter most:

- **No authentication (A-1), high risk in production.** Anyone who can reach the service can pay
  from any firm; it must sit behind an authenticated gateway that binds the payer to the caller.
- **Keys are reused only for retries (A-7), medium risk.** A denied request stays denied under its
  key, so after a top-up the client needs a new key; a new key on a retry pays twice.
- **Interpretations:** 400 for invalid input, 422 for business denials (including an unknown firm
  and a payment to oneself); repeated payees are allowed and recorded separately; unknown fields
  are rejected; limits: 1,000 payments per request, amount $0.01–$1,000,000,000, description 1–500
  characters, body 1 MiB. The two given tables keep their columns and meaning; integers are widened
  to `BIGINT`, `uuid` is native `UUID`, `firms` gets `opening_balance_cents`; new tables
  `bulk_payments`, `ledger_entries`, `idempotency_keys`.

## Issues I ran into

- **Latency target missed in load run 1:** p95 680 ms against 150 ms
  ([diagnosis](docs/load-test.md)). Three causes: Locust `constant_throughput` pacing synchronised
  600 users into one burst per second (`steady` now uses Poisson arrivals); nginx kept upstream
  connections for 60 s while Uvicorn closed them after 5 s, which got instances ejected (nginx
  `keepalive_timeout 4s`); 40 threads on a 1-CPU instance competed for the GIL while holding row
  locks (pool limited to 4 threads). A redundant payee `SELECT` under the lock was also removed.
- **Security audit** (Trail of Bits plugins, every finding verified with fp-check) led to fixes:
  SQL parameters no longer reach error logs, `/health` answers 503 on pool exhaustion instead of
  500, duplicate JSON keys are rejected, the request path is escaped in logs. The autotests also
  found that routing 404/405 did not use the contract error body; fixed.
- **Accepted risks** (owner decision): the body is read fully before the 1 MiB check (nginx caps it
  at 2 MiB, a directly reached instance does not: one 256 MiB request → 588 MiB peak RSS); local
  Compose publishes db, app and nginx ports on all interfaces with the local-dev password committed
  in `scripts/local-dev.env`, so a LAN host can reach them while the stack runs. Low: table-wide
  `UPDATE` grants, unbounded `DB_POOL_SIZE`, 500 on a connection lost at `BEGIN`/`COMMIT` (a retry
  with the same key is safe), the database owner can `TRUNCATE` the ledger.

## Possible improvements

1. Authentication that binds `payer_firm_uuid` to the caller; idempotency keys scoped per caller.
2. Streamed body limit; local Compose ports bound to `127.0.0.1`.
3. Retention for idempotency records; rate limiting at the gateway.
4. Column-level grants on `firms` and `idempotency_keys`; a read-only role for reconciliation.
5. Read endpoints (balance, history) and structured JSON logs.

## AI-assisted engineering workflow

I did not hand the task to an agent in one prompt. I used my multi-stage pipeline on **Claude
Code** with **Claude Opus 5.5** (financial logic needs accurate reasoning more than cheap tokens),
compacting the context before every gate. My role shifted from line-by-line review to managing
requirements, edge cases and contracts, and verifying through unit, integration, mutation,
security and load tests.

- [`CLAUDE.md`](CLAUDE.md): engineering rules and the phase workflow; [`rules/`](rules/): rule
  packs for HTTP APIs, database concurrency and money/ledger.
- [`.claude/`](.claude/): `agents/` (sub-agents with separate write permissions), `skills/` (the
  workflow commands, `/workflow-prd` to `/workflow-release`), `hooks/` (incl. the phase guard
  `guard_paths.py`, which limits the files each phase may write).
- [`ai-logs/`](ai-logs/): raw, unedited Claude Code transcripts.
- [`docs/todo.md`](docs/todo.md): work items with evidence. Other working files (traceability
  tables, raw run outputs, raw security reports) were removed from the tree; git history has them.

Other tools: **Plannotator** (I reviewed and approved every document, plan and code batch there)
and the **Trail of Bits plugins** in `vendor/` (`insecure-defaults`, `sharp-edges`,
`static-analysis`, `fp-check`) for the security audit.

What needed correcting along the way:

1. **Bloated tests.** Without hard simplicity and DRY rules for tests, the agent generated over 600
   redundant cases. I added code-simplicity rules (in the spirit of Karpathy's skills) and ran a
   separate agent to refactor them into dense parameterised checks: 644 → 390 tests in that step.
2. **Orchestration bottleneck.** The three agents (`scaffold` → `tests` → `implementer`) ran
   separately for every todo item, which added needless context switching. The pipeline now runs
   them once per batch of items.
3. **Load tuning.** With Sonnet as the implementing agent, tuning locks and the pool stalled; a
   research agent with my comments found the causes above, and we fixed them.

## Two quick questions

**How much time did you spend on this task?**

- [ ] Less than 3h
- [ ] 3h to 6h
- [x] **More than 6h (about 6.5 hours)** <!-- TODO(owner): update time -->

I started at 07:30 Tbilisi time (UTC+4) and finished at 15:00, with a one-hour break from 10:00 to
11:00. That is about **6.5 hours** of actual work.

**How proud are you of your work?**

- [ ] Very proud
- [ ] Fairly proud
- [x] **Good enough**
- [ ] Somewhat disappointed

Honestly, I rate the result as average: I think I could have done it better and cleaner. It is a
little disappointing that the task took this long. A large part of the time went into debugging
the agent workflow itself, cleaning up the bloated tests and tuning the load testing, not only into
the business logic. Still, the service fully works, is reliably protected against races and is
covered by all the checks it needs.
