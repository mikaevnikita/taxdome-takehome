# ADR 0003 — Mandatory idempotency key

Status: accepted

## Context
A retry by a load balancer, middleware or client must never move money that the client did not
explicitly ask to move again. Every request carries an idempotency key: a repeat with the same key
and content returns the first outcome; the same key with different content is rejected; concurrent
duplicates move money once.

## Decision
- Header `Idempotency-Key`, `^[A-Za-z0-9_-]{1,64}$`, required, scoped to the paying firm.
- Table `payment_requests(payer_firm_id, idempotency_key, kind, request JSONB, status_code,
  response JSONB, created_at)`, `UNIQUE (payer_firm_id, idempotency_key)`.
- The key is looked up **after** the payer row is locked, so requests with one (payer, key) run one
  after another and the second sees the committed row. No pending state, no "busy" replay.
- Same request = same payments in the same order (payee, amount in cents, description), compared by
  value with the stored normalised request. Different → 409.
- 201 and 422 outcomes are stored with the exact body and replayed. A stored 422 is replayed even
  after a top-up: the client sends a new request with a new key.
- Not stored: 400, 503, 500, and a 422 for an unknown payer (no payer row to scope the key to).

## Alternatives
- **Global key table claimed before the transfer**: needs a pending state and a "busy" answer for
  concurrent duplicates.
- **Request hash instead of the normalised request**: smaller, but not readable when investigating.
- **Optional key**: a client that forgets it can pay twice on a retry.

## Consequences
One request row per processed request, kept indefinitely (a retention job is a possible
improvement). A repeat with an unknown payer is processed again; it changes nothing.
