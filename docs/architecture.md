# Architecture

Status: accepted by owner, 2026-12-04; condensed at release.

## 1. Overview
Python 3.13, FastAPI + Uvicorn, SQLAlchemy 2.0 Core + psycopg 3, Alembic, PostgreSQL 17. See [PRD](PRD.md), [`api/openapi.yaml`](../api/openapi.yaml),
[README](../README.md), ADRs: [locking](adr/0001-locking-and-transaction-order.md), [ledger](adr/0002-ledger-schema.md), [idempotency key](adr/0003-mandatory-idempotency-key.md).

## 2. Package layout
| Package (`src/firm_payments/`) | Contains | May import |
|---|---|---|
| `domain` | `Money`, `parse_amount`, `Firm`, `plan_transfer`, domain errors | stdlib only |
| `application` | `MakeBulkPayment` use case, DTOs, ports (`UnitOfWork`, repositories) | `domain` |
| `infrastructure` | config, engine, tables, SQL repositories, `SqlUnitOfWork`, `reconcile` | inner layers, SQLAlchemy, psycopg |
| `interface` | routes, Pydantic schemas, error mapping | inner layers, FastAPI, Pydantic |

`main.py` is the composition root; import-linter enforces the table; `interface` and `infrastructure` never import each other.

## 3. Domain rules
Amounts match `^(0|[1-9][0-9]*)(\.[0-9]{1,2})?$` (ASCII) and become integer cents (bounds: section 5);
at most 1000 payments per request. `plan_transfer` checks, first failure wins: unknown firm, self
payment, insufficient funds, payee balance over the limit.

## 4. Use case
`MakeBulkPayment.execute` = one unit of work (section 6). Request hash: SHA-256 of canonical JSON of the parsed request (`"300"` equals `"300.00"`). Denials are stored like successes.

## 5. Database schema
Migration `0001`. Money is `BIGINT` cents; ids are `BIGINT GENERATED ALWAYS AS IDENTITY`.

| Table | Key columns | Constraints |
|---|---|---|
| `firms` | `id`, `name`, `balance_cents`, `uuid` (`UUID UNIQUE`), `opening_balance_cents` | both balances `BETWEEN 0 AND 9000000000000000000` |
| `idempotency_keys` | `key` (PK), `request_hash`, `outcome` (`JSONB`, NULL until stored), `created_at` | `key ~ '^[A-Za-z0-9_-]{1,64}$'` |
| `bulk_payments` | `id`, `uuid` (UNIQUE), `payer_firm_id`, `total_cents`, `idempotency_key` (UNIQUE, FK), `created_at` | `total_cents > 0` |
| `payments` | `id`, `payer_firm_id`, `payee_firm_id`, `amount_cents`, `description`, `bulk_payment_id`, `created_at` | amount `BETWEEN 1 AND 100000000000`; description 1..500 chars; `payer_firm_id <> payee_firm_id` |
| `ledger_entries` | `id`, `bulk_payment_id`, `firm_id`, `payment_id` (NULL for the debit), `amount_cents` (signed), `created_at` | `amount_cents <> 0` |

FKs: every `*firm_id`, `bulk_payment_id`, `payment_id` and `idempotency_key` column. Indexes: `payments(bulk_payment_id)`,
`ledger_entries(bulk_payment_id)`, `ledger_entries(firm_id)`. A bulk payment is one ledger transaction: −total for the
payer, +amount per payment, sum zero. Append-only: trigger `ledger_entries_no_update_delete` rejects UPDATE and DELETE.
Grants to the service role `app` (owns no table): `SELECT, UPDATE` on `firms`; `SELECT, INSERT, UPDATE` on
`idempotency_keys`; `SELECT, INSERT` on `bulk_payments`, `payments`, `ledger_entries`. `autotest_reader`: `SELECT` only.
Roles come from `scripts/db-init/01-roles.sh`; migrations run as the DB owner. `make reconcile` checks balance =
opening + Σ entries per firm, each bulk payment sums to 0 with debit = −total, and Σ balances is conserved.

## 6. Transaction, locking and timeouts
One request = one transaction, READ COMMITTED + explicit row locks; validation happens before it.
1. Claim: `INSERT INTO idempotency_keys ... ON CONFLICT (key) DO NOTHING RETURNING key` (waits for
   a concurrent holder). No row: other hash → 409, same hash → stored outcome; nothing written.
2. Lock firms in one statement, primary-key order:
   `SELECT id, uuid, balance_cents FROM firms WHERE uuid IN (...) ORDER BY id FOR UPDATE`.
3. Decide with `plan_transfer` on the locked rows.
4. If accepted: one `UPDATE firms ... FROM unnest(:ids, :cents)`, then multi-row inserts into
   `bulk_payments`, `payments` (`RETURNING id`), `ledger_entries`.
5. `UPDATE idempotency_keys SET outcome = ...` (denials too), commit, then respond.

One key, then firm rows in ascending id: A→B and B→A cannot deadlock. Per connection: `lock_timeout=2s`,
`statement_timeout=5s`, `idle_in_transaction_session_timeout=10s`. Pool per instance: `pool_size=DB_POOL_SIZE` (10),
`max_overflow=0`, `pool_timeout=2s`, `pool_pre_ping`, `hide_parameters`. The sync use case runs in Starlette's thread
pool, 4 threads per instance. Lock/statement timeout, deadlock, pool timeout or lost connection → 503, rollback, key free.

## 7. HTTP errors
Body `{"error": {"code", "message", "details"}}`, `details` only on 400; never tracebacks or SQL.
- 400 `invalid_request`: key header, content type, body > 1 MiB, duplicate JSON key, schema, amount, description.
- 409 `idempotency_key_conflict`: key reused with another request.
- 422 `unknown_firm` / `self_payment` / `insufficient_funds` / `balance_limit_exceeded` (also on replay).
- 404 `not_found`, 405 `method_not_allowed` (keeps `Allow`); 500 `internal_error`, logged once.
- 503 `service_busy` with `Retry-After: 1` (section 6); `GET /health` answers 503 when the DB is unreachable.

## 8. Configuration
`DATABASE_URL` is required, no default. Optional: `DB_POOL_SIZE` (10), `LOG_LEVEL` (INFO).

## 9. Local setup and tests
`docker-compose.yml`: `db`, `app`, `dev`. Tests use a separate database `firm_payments_test`.

## 10. Autotest topology
`make autotest-up`: `db`, `app`, `app2` behind nginx on port 8080 (upstream `keepalive_timeout 4s`).

## 11. Load-test topology
`loadtests/docker-compose.load.yml`: nginx → 3 app instances (1 CPU each) → PostgreSQL 17.
