# Firm Payments: bulk payment service

A web service that lets one accounting firm pay several other firms in a single, all-or-nothing
request (`POST /v1/bulk-payments`, contract in [`api/openapi.yaml`](api/openapi.yaml)). If the
payer's balance covers every payment, the service records the payments, debits the payer, credits
each payee and answers **201**; otherwise it denies the whole request with **422** and moves no
money. It runs as several load-balanced instances over one PostgreSQL database.

## How to run

Needs Docker with Compose v2, `make`, `curl` and `uuidgen`; nothing runs on the host Python.

```bash
git clone <this repo> taxdome && cd taxdome
make up        # PostgreSQL 17 + the service, migrations, the task's sample firms
make sample    # POST the task's sample request -> 201
make gate      # ruff, format, mypy --strict, import-linter, tests, 100 % domain coverage, pip-audit
make down
```

After `make sample` the balances are the ones from the task: Pinecrest $36,748.75, Lopez
$1,700.75, Nair $14,050.50.

**One difference from the task's example:** `Idempotency-Key` is mandatory, so the example
request without it gets 400. `make sample` sends:

```bash
curl -sS -X POST localhost:8000/v1/bulk-payments -H 'Content-Type: application/json' \
  -H "Idempotency-Key: $(uuidgen)" --data @scripts/sample_request.json
```

Responses: **201** paid (sent after commit); **422** denied as a whole (`insufficient_funds`,
`unknown_firm`, `self_payment`, `balance_limit_exceeded`); **400** invalid input or header;
**409** key reused with a different request; **503** + `Retry-After` on lock, statement or pool
timeout (rolled back, safe to retry with the same key). Every error has the body
`{"error": {"code", "message", "details"}}`, never a traceback, SQL or driver text.

Stack: Python 3.13 (pinned by the image), FastAPI + Uvicorn, Pydantic v2, SQLAlchemy 2.0 Core +
psycopg 3, PostgreSQL 17, Alembic, uv; pytest, mutmut, Locust + nginx, ruff, mypy, import-linter,
pip-audit. Design: [`docs/architecture.md`](docs/architecture.md) and [`docs/adr/`](docs/adr/).

## Approach

A concurrency bug here debits twice or pushes a balance below zero, so consistency and strict
validation come first. The code follows clean architecture (`domain` → `application` →
`infrastructure` / `interface` under `src/firm_payments/`), enforced by import-linter.

- **Concurrency is handled by the database**, not by in-process locks, because there are several
  instances ([ADR 0001](docs/adr/0001-locking-and-transaction-order.md)). One request is one
  READ COMMITTED transaction, opened only after parsing and validation: lock the payer and the
  payees in one statement (`… WHERE uuid = ANY(:uuids) ORDER BY id FOR UPDATE`) → look up the
  idempotency key → decide on the locked rows → write → commit. Locking in id order means A→B and
  B→A cannot deadlock; lock, statement and pool timeouts turn contention into 503 with nothing
  changed.
- **Money** is integer cents (`BIGINT`), never `float`, parsed strictly from strings
  (`^(0|[1-9][0-9]*)(\.[0-9]{1,2})?$`, ASCII digits only) and bounded so no sum can overflow.
  `CHECK` constraints repeat the core rules: no negative balance, positive amounts, no payment to
  oneself.

### Schema

The task's `firms` and `payments` tables are treated as existing platform tables: same columns
and meaning, changed only compatibly (64-bit ids, native `UUID`, `CHECK` constraints), and the
task's sample `INSERT` runs unchanged ([`scripts/seed_sample.sql`](scripts/seed_sample.sql)). Two
tables are added:

- `payment_requests`: one row per processed request — payer, idempotency key, the normalised
  request, the status (201 or 422) and the exact response body;
- `payment_request_payments`: links each payment to the request that created it (one request,
  many payments).

**`payments` is the movement record; there is no separate ledger**
([ADR 0002](docs/adr/0002-payments-as-movement-record.md)). On a real platform `payments` usually
serves display to clients, and firm balances also change outside this service (client invoice
payments land there). The correct design for a full audit trail is a separate double-entry ledger
next to it; I skipped it on purpose to keep the service small. The service still writes balances
and payments in one transaction and can never update or delete payments (it has only `SELECT`,
`INSERT` on them). Tests and load runs check balances from known starting points: for every firm
`balance = start + received − paid`, no balance is negative and the sum of balances is unchanged.

### Idempotency

Every request carries `Idempotency-Key`, scoped to the paying firm
([ADR 0003](docs/adr/0003-mandatory-idempotency-key.md)). The key is looked up under the payer's
row lock, so requests with one key run one after another and money moves at most once, also for
concurrent duplicates.

A repeat is answered from the stored outcome only if it is **the same request**: the same
payments in the same order (payee, amount in cents, description). A different request under a
used key gets 409. A stored 422 is replayed as is, even after the payer was topped up. This is
deliberate: if a middleware retried a denied request after a top-up, it must not turn into a
payment the client did not send again. After a top-up the client sends a new request with a new
key. Responses 400, 503 and 500 are not stored and do not use up the key.

### Beyond the task

`GET /health` answers 200 when the database is reachable and 503 otherwise. The task does not ask
for it; Docker healthchecks and the load balancer use it to wait for an instance and take a broken
one out of rotation.

## How it was verified

| What | Command | Result |
|---|---|---|
| Lint, format, types, layer contracts, unit + integration + API tests on real PostgreSQL, domain coverage, dependency audit | `make gate` | 94 passed, domain line and branch coverage 100 % |
| Mutation testing of the domain | `make mutation` | 104 of 106 mutants killed (98.1 %; threshold 60 %) |
| Black-box autotests: 2 instances behind nginx, clean database | `make autotest-up && make autotest && make autotest-down` | 8 of 8 passed |
| Load: 3 instances (1 CPU each) behind nginx, 10,000 firms | `make load-up && make load-run SCENARIO=steady` (or `hotspot`), `make load-down` | `steady`: 297 req/s with 10 payments each, p95 6 ms, p99 13 ms, 0 failures; `hotspot` (50 users on one payer): p99 110 ms, no deadlocks; balance check passed after both |

Each behaviour is tested once, at the lowest layer that can show it: pure rules in domain unit
tests, validation in one `parse_command` table, transactions and locks against the real database,
status codes and bodies in API tests. Concurrent tests, each with a timeout, cover 50 requests
competing for one balance, opposite-direction payments (no deadlock) and concurrent duplicates
with one key. Details: [`docs/architecture.md`](docs/architecture.md) section 10.

## Assumptions and known risks

- **No authentication, high risk in production.** Anyone who can reach the service can pay from
  any firm. It must sit behind an authenticated gateway that binds the payer to the caller.
- **A retry with a new key pays twice.** Clients reuse a key only to retry the same payment.
- **Interpretations:** 400 for invalid input, 422 for business denials (including an unknown firm
  and a payment to oneself); repeated payees are allowed and recorded as separate payments;
  unknown fields are rejected; limits: 1,000 payments per request, amount $0.01–$1,000,000,000,
  description 1–500 characters, body 1 MiB.
- **Accepted for now:** the body is read fully before the 1 MiB check (nginx caps it at 2 MiB);
  the local Compose file publishes ports on all interfaces with the local-dev password from
  `scripts/local-dev.env`; the service role has table-wide `UPDATE` on `firms`; a connection lost
  at `COMMIT` gives 500 although the commit may have happened (a retry with the same key is safe).
- **Code review leftovers (minor, accepted):** the 201 and 422 bodies are built in two places;
  `make mutation` reports the score but does not fail below 60 %; some public functions have no
  docstring.

## Possible improvements

1. Authentication that binds `payer_firm_uuid` to the caller.
2. A separate double-entry ledger with reconciliation against it.
3. Retention for `payment_requests`; rate limiting at the gateway.
4. Streamed body-size limit; local Compose ports bound to `127.0.0.1`; column-level grants.
5. Read endpoints (balance, payment history) and structured JSON logs.

## How I worked

The history has two commits. The first one is the earlier version of the service together with
everything that shows how it was built: the AI workflow (`CLAUDE.md`, rule packs, Claude Code
agents, skills and hooks), the task, the requirements, the todo list with evidence, the load-test
diagnosis, and the raw Claude Code transcripts in `ai-logs/`. The second commit reworks the service (the
schema above, mandatory content match for idempotency, a smaller test suite) and removes the
workflow material, so the tree looks like a production repository.

Tools: **Claude Code** with **Claude Opus 5.5** through a multi-stage workflow (requirements →
todo → design → tests → implementation → autotests → load tests → review → security audit), each
stage ending with my review in **Plannotator**; the **Trail of Bits** Claude plugins
(`insecure-defaults`, `sharp-edges`, `static-analysis`, `fp-check`) for the security audit.

## Two quick questions

**How much time did you spend on this task?**

- [ ] Less than 3h
- [ ] 3h to 6h
- [x] **More than 6h (about 6.5 hours)**

**How proud are you of your work?**

- [ ] Very proud
- [ ] Fairly proud
- [x] **Good enough**
- [ ] Somewhat disappointed
