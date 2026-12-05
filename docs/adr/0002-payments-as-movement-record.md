# ADR 0002 — Payments as the movement record, no separate ledger

Status: accepted

## Context
Every balance change must be traceable to the payments and the request that caused it. Firm
balances also change outside this service (for example, client invoice payments land on firm
balances), so a balance cannot be reconciled against this service's history alone. The task's
`firms` and `payments` tables and its sample `INSERT` must keep working.

## Decision
- `payments` (the task's columns) is the movement record: one row per credit; the payer's debit is
  the sum of the payments of one request. Written in the same transaction as the balances.
- `payment_requests` + `payment_request_payments` link each payment to the request that caused it
  (one request, many payments).
- No separate ledger, no opening-balance column, no reconciliation job. Balance checks in tests and
  load runs start from balances known to the test (fixture or seed).
- The service never updates or deletes payments (grants: `SELECT, INSERT`).

## Alternatives
- **Separate double-entry ledger** next to the client-facing `payments` table: the right choice for
  a full audit trail; skipped deliberately to keep the service small.
- **Request and key columns on `payments`**: mixes client-facing data with idempotency data.

## Consequences
No reconciliation of a balance against its full history. Conservation and per-firm balances are
verified from known starting points (architecture §10).
