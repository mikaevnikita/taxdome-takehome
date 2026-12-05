# ADR 0003 — Mandatory idempotency key

Status: accepted (2026-12-04)

## Context
PRD FR-12 (owner decision): every request must carry an idempotency key; repeats with the same
key and body return the first outcome; the same key with another body is rejected; concurrent
duplicates move money once.

## Decision
- Header `Idempotency-Key`, `^[A-Za-z0-9_-]{1,64}$`, global scope (not per payer, so a replay
  works even when the payer is unknown).
- Table `idempotency_keys(key PK, request_hash, outcome JSONB, created_at)`. The key is claimed
  first in the payment transaction with `INSERT … ON CONFLICT (key) DO NOTHING`. A concurrent
  duplicate waits on the unique index until the first commits, then reads the stored outcome.
- `request_hash` = SHA-256 of the canonical parsed request (amounts in cents), so formatting
  differences are the same request.
- Outcomes stored: 201 results and 422 denials. 400, 503 and 500 are not stored (their transaction
  is not opened or is rolled back), so the key stays free for a corrected retry.

## Alternatives
- Separate "claim" transaction before the payment transaction: needs a pending state and recovery
  after crashes. Claiming inside the same transaction avoids both.
- Optional key: rejected by the owner.

## Consequences
One extra row per request; no retention in this version (README improvement). A stored 422
(e.g. insufficient funds) stays the answer for that key; a new attempt needs a new key.
