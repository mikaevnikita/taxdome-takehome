# Rule pack: database concurrency and transactions

For services that run as several instances over one relational database and change shared rows.

## Synchronisation

1. **Cross-instance concurrency is guaranteed by the database.** Assume several load-balanced
   instances. In-process locks, mutexes, process-local caches of shared state or queues are never
   a synchronisation mechanism. Correctness comes from database transactions, row locks and
   constraints.
2. **Locks are taken in one global deterministic order** (rows sorted by primary key, locked in
   one statement such as `SELECT ... WHERE id = ANY(:ids) ORDER BY id FOR UPDATE`). Never lock
   rows one by one in request order.
3. No advisory locks, `SKIP LOCKED` or isolation-level tricks unless approved in `arch`.

## Transactions

- One business operation = **one database transaction**: every row it writes commits together or
  not at all.
- Order inside the transaction: resolve identifiers → lock every involved row in key order
  (rule 2) → re-read the state the decision depends on from the locked rows and check it →
  write → commit. Respond with success only after commit.
- Never decide on state read outside the lock.
- Keep transactions short: validation and parsing before the transaction opens; no network
  calls or slow work inside it.
- Configure statement and lock timeouts so contention cannot hang workers.
- Default isolation (READ COMMITTED) plus explicit row locks; any change is an `arch` decision.
- Any exception rolls back. Use the library's transaction context manager.

## Required tests (against the real database, each with a timeout)

- Parallel operations on the same rows never break an invariant.
- Operations that touch the same rows in opposite order never deadlock.
- A failed operation leaves no partial writes.
