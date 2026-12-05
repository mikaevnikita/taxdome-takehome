# ADR 0001 — Locking and transaction order

Status: accepted (2026-12-04)

## Context
Several load-balanced instances share one PostgreSQL database (PRD NFR-1, NFR-2). A bulk payment
reads the payer's balance, decides, and changes several firms' balances. Without coordination two
requests from one payer can both see enough funds and overspend; requests in opposite directions
can deadlock.

## Decision
One request = one transaction at READ COMMITTED with pessimistic row locks:
claim the idempotency key → `SELECT … FROM firms WHERE uuid = ANY(:uuids) ORDER BY id FOR UPDATE`
→ decide on the locked rows → write → commit. Locks are taken in one statement in primary-key
order. `lock_timeout`, `statement_timeout` and `idle_in_transaction_session_timeout` bound waiting;
timeouts become 503 `service_busy` with no effect.

## Alternatives
- **Conditional update** (`UPDATE firms SET balance = balance - :t WHERE id = :p AND balance >= :t`):
  correct for the payer alone, but credits to payees still need ordered locks and the decision
  logic leaks into SQL.
- **SERIALIZABLE isolation with retries**: correct but needs a retry loop and gives
  unpredictable latency under the hot-spot scenario; isolation changes are discouraged by the
  rule pack.
- **Advisory locks / in-process locks**: forbidden by the `db-concurrency` rule pack.

## Consequences
Requests from one hot payer are serialised (expected; measured by the hot-spot load scenario).
Deadlock-free by construction. Correctness does not depend on the number of instances.
