# ADR 0001 — Locking and transaction order

Status: accepted

## Context
Several load-balanced instances share one PostgreSQL database. A bulk payment reads the payer's
balance, decides, and changes several firms' balances. Without coordination two requests from one
payer can both see enough funds and overspend; requests in opposite directions can deadlock.

## Decision
One request = one transaction at READ COMMITTED with pessimistic row locks:
`SELECT … FROM firms WHERE uuid = ANY(:uuids) ORDER BY id FOR UPDATE` → look up the idempotency
key under the payer's lock (ADR 0003) → decide on the locked rows → write → commit. Locks are taken
in one statement in primary-key order. `lock_timeout`, `statement_timeout` and
`idle_in_transaction_session_timeout` bound waiting; timeouts become 503 `service_busy` with no
effect.

## Alternatives
- **Conditional update** (`UPDATE firms SET balance = balance - :t WHERE id = :p AND balance >= :t`):
  correct for the payer alone, but credits to payees still need ordered locks and the decision
  logic leaks into SQL.
- **SERIALIZABLE isolation with retries**: correct, but needs a retry loop and gives unpredictable
  latency when one payer is hot.
- **Advisory or in-process locks**: in-process locks do not work across instances; advisory locks
  add a second locking scheme next to the row locks that are needed anyway.

## Consequences
Requests from one hot payer are serialised (measured by the `hotspot` load scenario).
Deadlock-free by construction. Correctness does not depend on the number of instances.
