-- Sample firms from the task statement (its sample INSERT, unchanged). Run as the database owner (`make seed`).
-- The INSERT is the task's statement, unchanged. It runs on a fresh database only: `make seed`
-- skips this file when `firms` already has rows.
BEGIN;

INSERT INTO firms (id, name, balance_cents, uuid)
VALUES (1, 'Pinecrest CPA Group', 5000000, '3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41'),
       (2, 'Lopez Bookkeeping', 50000, '8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10'),
       (3, 'Nair Tax Services', 200000, 'e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25');

-- Explicit ids do not advance the identity sequence; move it past the highest id so later
-- inserts without an id (fixtures, load seed) do not collide.
SELECT setval(pg_get_serial_sequence('firms', 'id'), (SELECT max(id) FROM firms));

COMMIT;
