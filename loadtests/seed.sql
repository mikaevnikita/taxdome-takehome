-- Load-test seed (10,000 firms). Run as the database owner by loadtests/prepare.sh.
--
-- Deterministic and repeatable: firm n (1..10000) has id n, name 'Load Test Firm 0000n' and
-- uuid md5('loadtest-firm-' || n)::uuid; loadtests/common.py derives the same uuids, so the
-- load generator needs no read access. Re-running on a seeded database changes nothing
-- (ON CONFLICT DO NOTHING; the snapshot below is taken only once); a fresh state is
-- `make load-up` (it drops the volume first).
--
-- Balances:
-- * every firm: $1,000,000.00 (100,000,000 cents). The steady scenario moves about $2,500 per
--   request between random firms; at 300 req/s for 5 min a firm pays ~9 requests (~$23k) and
--   receives about the same, so `insufficient_funds` practically never happens. The largest
--   possible balance after a run stays ~11 orders of magnitude under the balance limit
--   ($90,000,000,000,000,000.00), so `balance_limit_exceeded` never happens either.
-- * firm 5000, the hot-spot payer: $1,000,000,000.00 (100,000,000,000 cents), enough for the
--   whole hot-spot run (about 200 req/s x 2 min x ~$505 per request = ~$12M) to stay 201.
--
-- Start balances (balance check, docs/architecture.md section 10): `firms` has no opening
-- balance column, so the seeded balances are copied into `loadtest.start_balances`, a table of
-- the load-test tooling in its own schema, outside the service's tables (the service role `app`
-- has no grant on it). The copy is taken once, while `payments` is still empty; every later
-- run is checked against it: balance = start + received - paid over all payments.
BEGIN;

INSERT INTO firms (id, name, balance_cents, uuid)
SELECT n,
       'Load Test Firm ' || lpad(n::text, 5, '0'),
       CASE WHEN n = 5000 THEN 100000000000 ELSE 100000000 END,
       md5('loadtest-firm-' || n)::uuid
FROM generate_series(1, 10000) AS n
ON CONFLICT DO NOTHING;

-- Explicit ids do not advance the identity sequence; move it past the highest id.
SELECT setval(pg_get_serial_sequence('firms', 'id'), (SELECT max(id) FROM firms));

CREATE SCHEMA IF NOT EXISTS loadtest;

CREATE TABLE IF NOT EXISTS loadtest.start_balances (
    firm_id       BIGINT PRIMARY KEY,
    balance_cents BIGINT NOT NULL
);

-- Snapshot once, before any payment exists; a later seed run keeps the first snapshot.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM loadtest.start_balances) THEN
        IF EXISTS (SELECT 1 FROM payments) THEN
            RAISE EXCEPTION 'load seed: payments exist but no start balances were taken; run make load-up';
        END IF;
        INSERT INTO loadtest.start_balances (firm_id, balance_cents)
        SELECT id, balance_cents FROM firms;
    END IF;
END
$$;

-- The invariant check reads the snapshot as the SELECT-only role.
GRANT USAGE ON SCHEMA loadtest TO autotest_reader;
GRANT SELECT ON loadtest.start_balances TO autotest_reader;

COMMIT;

-- Fresh planner statistics for the seeded table.
ANALYZE firms;

-- Fail the seed when the expected data set is not there (e.g. a database that already held
-- other firms with the same ids) or the snapshot does not cover exactly these firms.
DO $$
BEGIN
    IF (SELECT count(*) FROM firms WHERE uuid = md5('loadtest-firm-' || id)::uuid) <> 10000 THEN
        RAISE EXCEPTION 'load seed: expected 10000 load-test firms';
    END IF;
    IF (SELECT count(*) FROM loadtest.start_balances s JOIN firms f ON f.id = s.firm_id) <> 10000
       OR (SELECT count(*) FROM loadtest.start_balances) <> 10000 THEN
        RAISE EXCEPTION 'load seed: expected start balances for exactly the 10000 firms';
    END IF;
END
$$;
