-- Firms for the black-box autotests (autotests/README.md).
-- Loaded once by `make autotest-up` as the database owner (psql, ON_ERROR_STOP=1), right after
-- the migrations, on an empty database. No payments are inserted: every payment in the database
-- afterwards was made by the service during the run, so the balance check
-- (docs/architecture.md section 10) uses the balances below as the starting balances.
--
-- Every test owns its firms; nothing is shared between tests. The starting balances are repeated
-- as constants in the test modules; each test checks them before it acts and asks for a fresh
-- `make autotest-up` if they differ (a previous run already moved the money).
-- UUID scheme: 'acNN0000-0000-4000-8000-0000000000FF': one fixed prefix acNN per test, firm FF.
BEGIN;

-- The task's sample firms: the same statement as scripts/seed_sample.sql, unchanged.
INSERT INTO firms (id, name, balance_cents, uuid)
VALUES (1, 'Pinecrest CPA Group', 5000000, '3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41'),
       (2, 'Lopez Bookkeeping', 50000, '8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10'),
       (3, 'Nair Tax Services', 200000, 'e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25');

-- Explicit ids do not advance the identity sequence; move it past them for the rows below.
SELECT setval(pg_get_serial_sequence('firms', 'id'), (SELECT max(id) FROM firms));

INSERT INTO firms (name, balance_cents, uuid)
VALUES
    -- test_insufficient_funds: payer with $100.00 sends $100.01 in two payments.
    ('Insufficient funds payer',     10000, 'ac020000-0000-4000-8000-000000000001'),
    ('Insufficient funds payee',         0, 'ac020000-0000-4000-8000-000000000002'),
    -- test_invalid_request: an invalid body (nothing may change).
    ('Invalid request payer',        10000, 'ac060000-0000-4000-8000-000000000001'),
    ('Invalid request payee',            0, 'ac060000-0000-4000-8000-000000000002'),
    -- test_missing_idempotency_key: a valid body without Idempotency-Key (nothing may change).
    ('Missing key payer',            10000, 'ac070000-0000-4000-8000-000000000001'),
    ('Missing key payee',                0, 'ac070000-0000-4000-8000-000000000002'),
    -- test_concurrent_requests_from_one_payer: $1,000.00 payer, 50 concurrent $100.00 requests.
    ('Concurrent payer',            100000, 'ac110000-0000-4000-8000-000000000001'),
    ('Concurrent payee',                 0, 'ac110000-0000-4000-8000-000000000002'),
    -- test_repeat_with_same_key: a 201 repeated with the same key and content.
    ('Repeat payer',                100000, 'ac140000-0000-4000-8000-000000000001'),
    ('Repeat payee',                     0, 'ac140000-0000-4000-8000-000000000002'),
    -- test_same_key_different_content: the same key with different content.
    ('Key conflict payer',          100000, 'ac160000-0000-4000-8000-000000000001'),
    ('Key conflict payee',               0, 'ac160000-0000-4000-8000-000000000002'),
    -- test_concurrent_identical_requests: identical requests with one key in parallel.
    ('Identical requests payer',    100000, 'ac180000-0000-4000-8000-000000000001'),
    ('Identical requests payee 1',       0, 'ac180000-0000-4000-8000-000000000002'),
    ('Identical requests payee 2',       0, 'ac180000-0000-4000-8000-000000000003');

COMMIT;
