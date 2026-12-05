# PRD — Firm Payments (bulk payment service)

Status: accepted by owner, 2026-12-04

Source: [`docs/REQ.md`](REQ.md), the task statement transcribed from `TA Firm Payments.pdf`.
This document says **what** the service must do and **why**. It names no technology.

---

## 1. Context and goals

Accounting firms on the platform each hold a balance. Firms owe each other money (overflow work,
handed-over returns, referral fees) and settle these debts through their balances. Paying firms one
by one is slow, so a firm may pay everyone it owes in **one bulk request**.

Goals:

- **G-1.** A firm pays several firms in one request, and the request is **all or nothing**: either
  every payment is made or none is.
- **G-2.** A firm can never spend more than its balance, even when many requests arrive at the same
  time on different service instances.
- **G-3.** Every movement of money can be traced and checked afterwards (audit trail).
- **G-4.** Reviewers can clone, run and verify the service, including the sample request.

## 2. Actors

| Actor | Role |
|---|---|
| Paying firm (payer) | Sends a bulk payment request that debits its balance. |
| Receiving firm (payee) | Gets its balance credited. Takes no action in the request. |
| Operator | Runs the service, seeds firms, checks that balances and the payment history agree. |

## 3. Out of scope

- Authentication and authorisation of the caller (see A-1).
- Creating, editing or deleting firms; deposits to and withdrawals from the platform (firms exist
  with their balances, e.g. seeded as in the task).
- Currencies other than US dollars; fees; exchange rates.
- Reversing or refunding a payment.
- Reading balances or payment history through the service, other than a health check.
- A user interface.

## 4. Functional requirements

**FR-1. Bulk payment request.** The service accepts a bulk payment request from one paying firm.
The request names the payer by its public identifier and lists one or more payments; each payment
has an amount, the public identifier of the payee and a description (format in `docs/REQ.md`).

**FR-2. Amount format.** An amount is a string with a positive number of US dollars and at most
two decimal places: digits, optionally followed by a dot and one or two digits (`"300"`,
`"5800.5"`, `"1200.75"`). It is converted exactly into whole cents. Everything else is rejected:
zero, negatives, signs, exponents, spaces, more than two decimals, a dot without digits on either
side, leading zeros (except a single `0` before the dot, as in `"0.50"`), non-ASCII digits, and
JSON numbers, booleans or `null` instead of a string.

**FR-3. Request validation.** A request is invalid, and rejected with no effect, when: the
idempotency key (FR-12) is missing or malformed; the body is
not valid JSON or not an object; a required field is missing, `null` or of the wrong type; an
identifier is not a well-formed UUID; the payment list is empty or longer than the limit (NFR-5);
a description is outside its length limit (NFR-5); an amount breaks FR-2 or NFR-5; the request
contains fields the format does not define.

**FR-4. Firms must exist.** The payer and every payee must be existing firms. If any of them does
not exist, the whole request is denied with no effect.

**FR-5. No payment to oneself.** A payment whose payee is the payer is not allowed; the whole
request is denied with no effect.

**FR-6. Several payments to the same payee.** A request may contain several payments to the same
payee (the sample does). Each is a separate payment; the payee is credited with their sum.

**FR-7. Sufficient funds.** The total of all payments in the request is computed by the service.
If the payer's balance at the moment of the decision is less than the total, the **entire request
is denied** with HTTP 422 and nothing changes.

**FR-8. Successful payment.** Otherwise, in one indivisible step, the service:
1. records every payment (payer, payee, amount in cents, description);
2. debits the payer's balance by the total;
3. credits each payee's balance by the sum of its payments;
4. records the money movement in an append-only ledger (FR-10);

and only then answers HTTP 201 with the created payments (FR-11).

**FR-9. Balances never go negative.** No sequence of requests, concurrent or not, can make any
firm's balance negative or larger than the balance limit (NFR-5).

**FR-10. Ledger.** Every balance change is recorded in an append-only ledger in the same step as
the change. One bulk payment is one ledger transaction whose entries (a debit of the payer, a
credit per payment) sum to zero; it links to the payments it caused and has a creation time.
Ledger records are never changed or deleted. For every firm, balance = opening balance + sum of its
ledger entries; the operator can check this for all firms at any time.

**FR-11. Responses.** Every response has a stable machine-readable body:
- **201** — identifier of the bulk payment, the created payments (id, payee identifier, amount as a
  string with two decimals, description) and the total.
- **422** — denied by a business rule (FR-4, FR-5, FR-7, NFR-5 balance limit): an error code saying
  which rule, and a human-readable message.
- **400** — malformed or invalid request, including a missing idempotency key (FR-2, FR-3,
  FR-12): an error code and the offending fields.
- **409** — the idempotency key was already used with a different body (FR-12).
- Other errors: a generic error code. No response ever contains internal details (stack traces,
  database messages, queries).

**FR-12. Mandatory idempotency key.** Every request **must** carry an idempotency key chosen by
the client. A request without a key, or with a malformed one, is **not processed**: it is rejected
with 400 and has no effect. A repeated request with the same key and the same body returns the
outcome of the first one (same status and body) and moves no money again. The same key with a
different body is rejected with an idempotency-conflict error and has no effect. Two concurrent
requests with the same key move money at most once.

## 5. Non-functional requirements

**NFR-1. Several instances.** The service runs as several identical instances behind a load
balancer over one shared relational database. Correctness must not depend on which instance serves
a request or on any state kept inside an instance.

**NFR-2. Concurrency safety.** Any number of concurrent requests, on any instances, touching the
same firms in any combination and order, produce the same result as some one-at-a-time order of
those requests: no lost updates, no overspending, no negative balance. Requests touching the same
firms in opposite directions (A pays B while B pays A) both complete or are denied on their own
merits; neither hangs.

**NFR-3. Atomicity and durability.** A request is either fully applied or not applied at all,
including when the service or database fails mid-request. A 201 is sent only after the change is
durable.

**NFR-4. Conservation.** The sum of all firm balances never changes through bulk payments. Debits
equal credits for every request.

**NFR-5. Limits:**
- payments per request: 1 to 1,000;
- one payment amount: $0.01 to $1,000,000,000.00;
- description: 1 to 500 characters, not only whitespace;
- request body: at most 1 MiB;
- a request that would push any payee's balance above the balance limit
  ($90,000,000,000,000,000.00, about the largest value that can be stored safely) is denied with
  422 and no effect.

**NFR-6. Performance**, measured on the reference
setup of 3 service instances behind one load balancer and one database, with 10,000 firms:
- sustained throughput: **300 requests/s** with 10 payments per request, random firms; requests
  arrive at random, independent intervals (Poisson arrivals), not in synchronised bursts (owner
  decision 2026-12-04, LT-1-1);
- latency at that load: **p95 ≤ 150 ms, p99 ≤ 400 ms**;
- server errors (5xx) and timeouts: **< 0.1 %** of requests;
- hot-spot scenario: 50 concurrent clients all paying from the **same** payer: no invariant broken,
  no deadlock, p99 ≤ 2 s;
- after every load run all invariants hold (FR-9, FR-10 reconciliation, NFR-4).

**NFR-7. Bounded waiting.** A request never waits indefinitely on contention; past a time limit it
fails with a retryable server-busy error and no effect.

**NFR-8. Operability.** The service starts with one command from a clean checkout, fails fast with
a clear message when required configuration is missing, exposes a health check, and logs each
request's outcome without logging full request bodies.

**NFR-9. Verifiability.** The sample from the task can be run end to end and gives exactly the
balances in `docs/REQ.md`. A reconciliation check (FR-10) can be run on demand.

## 6. Assumptions

| ID | Assumption | Risk |
|---|---|---|
| A-1 | Callers are trusted internal clients; the service does not authenticate them. Anyone who can reach it can move any firm's money. | High in production: must sit behind an authenticated gateway. Recorded in the README as the first improvement. |
| A-2 | Firms and opening balances are created outside the service (seed data). Opening balance = the seeded balance. | Low. |
| A-3 | The two tables from the task keep their columns and meaning; new tables and columns may be added (ledger, idempotency) and types may be widened. | Low; a reviewer may expect the exact schema. |
| A-4 | Amounts are US dollars only; one cent is the smallest unit. | Low. |
| A-5 | The sufficiency check uses the payer's balance at the moment of the decision, after earlier committed requests. Credits the payer receives later do not help an already denied request. | Low. |
| A-6 | A payer that also appears as a payee is not allowed (FR-5), so a request can never fund itself. | Low. |
| A-7 | Clients generate a fresh unique idempotency key per intended bulk payment and reuse it only for retries of that payment. Keys are kept long enough to cover client retries (retention period decided in `arch`). | Medium: a client that reuses a key for a new payment gets the old outcome or a conflict; a client that makes a new key on retry can pay twice. |
| A-8 | Payment descriptions are free text and are stored and returned as is. | Low. |

## 7. Acceptance criteria

| ID | Given | When | Then | Covers |
|---|---|---|---|---|
| AC-1 | The three firms seeded as in `docs/REQ.md` | Pinecrest sends the sample request | 201; three payments recorded; balances Pinecrest $36,748.75, Lopez $1,700.75, Nair $14,050.50; total in the response $13,251.25 | FR-1, FR-6, FR-8, FR-11 |
| AC-2 | A payer with balance $100.00 | It sends payments totalling $100.01 | 422 with the insufficient-funds code; no payment, ledger entry or balance change | FR-7, FR-11 |
| AC-3 | A payer with balance $100.00 | It sends payments totalling exactly $100.00 | 201; payer balance $0.00 | FR-7, FR-8 |
| AC-4 | Any valid request | Amounts `"300"`, `"5800.5"`, `"1200.75"`, `"0.01"` | Accepted and stored as 30000, 580050, 120075, 1 cents | FR-2 |
| AC-5 | Any request | An amount is `"0"`, `"0.00"`, `"-1"`, `"+1"`, `"1e3"`, `" 1"`, `"1.234"`, `"1."`, `".5"`, `"01"`, `"١٢"`, `12`, `true`, `null`, or missing | 400 naming the field; nothing changes | FR-2, FR-3, FR-11 |
| AC-6 | Any request | Body is not JSON, not an object, has a missing / `null` / wrong-typed / unknown field, a malformed UUID, an empty payment list, or exceeds a size limit | 400; nothing changes | FR-3, NFR-5 |
| AC-6a | An otherwise valid request that would succeed | It is sent without an idempotency key, or with a malformed one | 400 naming the key; no payment, ledger entry or balance change | FR-3, FR-12 |
| AC-7 | Seeded firms | The payer or any payee does not exist | 422 with the unknown-firm code; nothing changes | FR-4 |
| AC-8 | Seeded firms | A payment's payee is the payer | 422 with the self-payment code; nothing changes | FR-5 |
| AC-9 | A request whose last payment is invalid or whose payee does not exist | It is sent | No payment from the request is recorded and no balance changes | FR-8, NFR-3 |
| AC-10 | A payer with balance $1,000.00 and the service on several instances | 50 concurrent requests of $100.00 each from that payer, spread over instances | Exactly 10 get 201, 40 get 422; payer balance $0.00; never negative | FR-9, NFR-1, NFR-2 |
| AC-11 | Firms A and B with funds | Many concurrent requests A→B and B→A | All complete within the timeout with 201 or 422; no deadlock; balances and ledger agree | NFR-2, NFR-7 |
| AC-12 | Any history of requests | Reconciliation is run | For every firm, balance = opening balance + its ledger entries; every ledger transaction sums to zero; the sum of all balances is unchanged | FR-10, NFR-4 |
| AC-13 | A payee near the balance limit | A payment would push it over | 422 with the balance-limit code; nothing changes | NFR-5, FR-9 |
| AC-14 | A request with an idempotency key that was already processed (201 or 422) | It is sent again with the same key and body | Same status and body as the first time; no money moves again | FR-12 |
| AC-14a | An idempotency key already used | A request with that key and a different body is sent | 409 idempotency conflict; nothing changes | FR-12 |
| AC-14b | A payer with funds | Several identical requests with the same key are sent concurrently | Money moves exactly once; every response is the same 201 or a retryable busy error, never a second payment | FR-12, NFR-2 |
| AC-15 | Any error, including an internal failure | The response is read | It has the stable error body and no stack trace, query or database message | FR-11 |
| AC-16 | Required configuration is missing | The service starts | It refuses to start with a clear message | NFR-8 |
| AC-17 | The reference setup from NFR-6 | The load scenarios run | Targets of NFR-6 are met and AC-12 holds afterwards | NFR-6 |

## 8. Decisions

Owner's answers to the first review round (2026-12-04), already reflected above:

| Q | Decision |
|---|---|
| Q-1 | 400 for invalid input, 422 for business denial. |
| Q-2 | Unknown payer or payee: 422, nothing happens. |
| Q-3 | A firm paying itself: the whole request is rejected with 422. |
| Q-4 | Every request must have an idempotency key; requests without one are not processed (FR-12). |
| Q-5 | Limits accepted as proposed (NFR-5). |
| Q-6 | New tables may be added; integer columns widened to 64-bit. |
| Q-7 | Unknown fields are rejected with 400. |
| Q-8 | Performance targets accepted as proposed (NFR-6). |
| Q-9 | No read endpoints; only the payment endpoint and a health check. |

## 9. Open questions

None.
