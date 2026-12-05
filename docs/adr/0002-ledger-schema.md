# ADR 0002 — Ledger schema

Status: accepted (2026-12-04)

## Context
The `money-ledger` rule pack requires an append-only, double-entry ledger written in the same
transaction as balance changes, with reconciliation against opening balances. The task's two
tables (`firms`, `payments`) cannot hold this: `payments` has no sign, no grouping and no debit row.

## Decision
- `bulk_payments` — one row per accepted request; it is the ledger transaction (id, uuid, payer,
  total, idempotency key, created_at).
- `ledger_entries` — signed entries: one debit of the payer (−total) and one credit per payment
  (+amount, linked to its `payments` row). Entries per bulk payment sum to zero.
- `payments` keeps the task's columns and gains `bulk_payment_id` and `created_at`.
- `firms.opening_balance_cents` — fixed at creation; reconciliation is
  `balance_cents = opening_balance_cents + Σ entries`.
- Append-only: trigger rejecting UPDATE/DELETE plus `SELECT, INSERT`-only grants (owner Q-8).

## Alternatives
- Treat `payments` as the ledger: no debit entry, no zero-sum property, no place for future
  deposits/withdrawals.
- An "opening balance" ledger entry per firm instead of a column: breaks the zero-sum rule unless
  an external "platform" account is modelled — more concepts than the task needs.

## Consequences
One extra row per request plus one per payment. Reconciliation is one SQL query, runnable on
demand (`make reconcile`).
