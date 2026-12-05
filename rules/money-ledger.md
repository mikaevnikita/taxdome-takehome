# Rule pack: money and ledger

For services that store or move money or other balances. Requires `db-concurrency.md`.

## Representation
- Money is an **integer number of minor units** (e.g. cents) in the domain and the database,
  stored as `BIGINT`. Never `float`, not even temporarily. `Decimal` only if approved in `arch`.
- Incoming amounts are parsed strictly from strings by a documented format (e.g.
  `^\d+(\.\d{1,2})?$`) straight into minor units. Reject everything else: zero (unless the spec
  allows it), negatives, exponents, whitespace, signs, missing or extra decimals, non-ASCII
  digits, JSON numbers and booleans where a string is expected (`bool` is an `int` in Python).
- Every amount and every total has a documented upper bound; arithmetic must not exceed the
  column type, including the resulting balance of a credited account.
- Totals are computed by the server, never accepted from the client.

## Ledger (mandatory)
- **Every balance change is recorded in an append-only ledger**, written in the **same
  transaction** as the balance change. No balance changes without ledger entries.
- **Double entry:** each money movement is one ledger transaction whose entries (signed amounts
  per account) **sum to zero** — e.g. one debit of the payer, one credit per payee.
- Ledger rows are **never updated or deleted**; a correction is a new compensating transaction.
  Enforce it in the database where possible (no UPDATE/DELETE grants, or a trigger approved in
  design).
- Each ledger transaction has an id linking all its entries and the business operation
  (request, payment rows) that caused it, plus a creation timestamp.
- The stored balance is a projection of the ledger:
  `balance == opening balance + sum(entries of the account)`. A **reconciliation check** (test
  and a runnable script/query) proves it for every account.
- The exact ledger schema is a design decision recorded in `docs/architecture.md`; an existing
  journal table may serve only if it has all the properties above.

## Integrity
- A balance never goes below zero unless the spec says otherwise: checked in code **under the
  row lock** and enforced by `CHECK (balance >= 0)`. Amounts have `CHECK (amount > 0)` where the
  sign is implied by the column.
- Debits equal credits for every operation; the sum of all balances changes only through
  explicitly modelled external deposits/withdrawals.
- Behaviour for duplicates is decided in requirements and tested (several movements to the same
  account in one request, an account paying itself, the same request sent twice).
- Missing authentication/authorisation or idempotency in a task is recorded as an explicit
  assumption with its risk, not silently ignored.


## Required tests

- Ledger reconciliation: every account's balance equals its opening balance plus its entries.
- Every ledger transaction's entries sum to zero; a denied operation writes no entries.
- Amount parsing edge cases and bounds; totals conserved under concurrent operations.
