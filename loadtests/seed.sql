-- Load-test seed (PRD NFR-6: 10,000 firms). Run as the database owner by loadtests/prepare.sh.
--
-- Deterministic and repeatable: firm n (1..10000) has id n, name 'Load Test Firm 0000n' and
-- uuid md5('loadtest-firm-' || n)::uuid; loadtests/common.py derives the same uuids, so the
-- load generator needs no read access. Re-running on a seeded database changes nothing
-- (ON CONFLICT DO NOTHING); a fresh state is `make load-up` (it drops the volume first).
--
-- Balances (opening balance = seeded balance, PRD A-2):
-- * every firm: $1,000,000.00 (100,000,000 cents). The steady scenario moves about $2,500 per
--   request between random firms; at 300 req/s for 5 min a firm pays ~9 requests (~$23k) and
--   receives about the same, so `insufficient_funds` practically never happens. The largest
--   possible balance after a run stays ~11 orders of magnitude under the NFR-5 limit
--   ($90,000,000,000,000,000.00), so `balance_limit_exceeded` never happens either.
-- * firm 5000, the hot-spot payer: $1,000,000,000.00 (100,000,000,000 cents), enough for the
--   whole hot-spot run (about 200 req/s x 2 min x ~$505 per request = ~$12M) to stay 201.
BEGIN;

INSERT INTO firms (id, name, balance_cents, uuid, opening_balance_cents)
OVERRIDING SYSTEM VALUE
SELECT n,
       'Load Test Firm ' || lpad(n::text, 5, '0'),
       CASE WHEN n = 5000 THEN 100000000000 ELSE 100000000 END,
       md5('loadtest-firm-' || n)::uuid,
       CASE WHEN n = 5000 THEN 100000000000 ELSE 100000000 END
FROM generate_series(1, 10000) AS n
ON CONFLICT DO NOTHING;

-- Explicit ids do not advance the identity sequence; move it past the highest id.
SELECT setval(pg_get_serial_sequence('firms', 'id'), (SELECT max(id) FROM firms));

COMMIT;

-- Fresh planner statistics for the seeded table.
ANALYZE firms;

-- Fail the seed when the expected data set is not there (e.g. a database that already held
-- other firms with the same ids).
DO $$
BEGIN
    IF (SELECT count(*) FROM firms WHERE uuid = md5('loadtest-firm-' || id)::uuid) <> 10000 THEN
        RAISE EXCEPTION 'load seed: expected 10000 load-test firms';
    END IF;
END
$$;
