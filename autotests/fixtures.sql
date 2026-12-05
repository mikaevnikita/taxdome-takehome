-- Firms for the black-box acceptance autotests (autotests/README.md).
-- Loaded once by `make autotest-up` as the database owner (psql, ON_ERROR_STOP=1), right after
-- the migrations, on an empty database. Opening balance = seeded balance (PRD A-2), so the
-- reconciliation (AC-12) holds for every firm here.
--
-- Every test owns its firms; nothing is shared between tests. Tests that move money check their
-- starting balances first and ask for a fresh `make autotest-up` if a previous run used them.
-- UUID scheme: 'acNN....-0000-4000-8000-0000000000FF' = AC-NN, firm FF.
BEGIN;

-- AC-1: the three sample firms of docs/REQ.md, with the ids and balances of the task.
INSERT INTO firms (id, name, balance_cents, uuid, opening_balance_cents)
OVERRIDING SYSTEM VALUE
VALUES (1, 'Pinecrest CPA Group', 5000000, '3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41', 5000000),
       (2, 'Lopez Bookkeeping',     50000, '8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10',   50000),
       (3, 'Nair Tax Services',    200000, 'e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25',  200000);

-- Explicit ids do not advance the identity sequence; move it past them for the rows below.
SELECT setval(pg_get_serial_sequence('firms', 'id'), (SELECT max(id) FROM firms));

INSERT INTO firms (name, balance_cents, uuid, opening_balance_cents)
VALUES
    -- AC-2: payer with $100.00 sends $100.01.
    ('AC-2 payer',             10000, 'ac020000-0000-4000-8000-000000000001',  10000),
    ('AC-2 payee',                 0, 'ac020000-0000-4000-8000-000000000002',      0),
    -- AC-3: payer with $100.00 sends exactly $100.00.
    ('AC-3 payer',             10000, 'ac030000-0000-4000-8000-000000000001',  10000),
    ('AC-3 payee',                 0, 'ac030000-0000-4000-8000-000000000002',      0),
    -- AC-4: accepted amount formats.
    ('AC-4 payer',           1000000, 'ac040000-0000-4000-8000-000000000001', 1000000),
    ('AC-4 payee',                 0, 'ac040000-0000-4000-8000-000000000002',      0),
    -- AC-5: rejected amounts (nothing may change).
    ('AC-5 payer',             10000, 'ac050000-0000-4000-8000-000000000001',  10000),
    ('AC-5 payee',                 0, 'ac050000-0000-4000-8000-000000000002',      0),
    -- AC-6: malformed requests (nothing may change).
    ('AC-6 payer',             10000, 'ac060000-0000-4000-8000-000000000001',  10000),
    ('AC-6 payee',                 0, 'ac060000-0000-4000-8000-000000000002',      0),
    -- AC-6a: missing or malformed Idempotency-Key; the same request then succeeds with a key.
    ('AC-6a payer',            10000, 'ac06a000-0000-4000-8000-000000000001',  10000),
    ('AC-6a payee',                0, 'ac06a000-0000-4000-8000-000000000002',      0),
    -- AC-7: unknown payer or payee (ac07ffff-... is deliberately not inserted).
    ('AC-7 payer',             10000, 'ac070000-0000-4000-8000-000000000001',  10000),
    ('AC-7 payee',                 0, 'ac070000-0000-4000-8000-000000000002',      0),
    -- AC-8: a payment to the payer itself.
    ('AC-8 payer',             10000, 'ac080000-0000-4000-8000-000000000001',  10000),
    ('AC-8 payee',                 0, 'ac080000-0000-4000-8000-000000000002',      0),
    -- AC-9: last payment invalid or to an unknown firm.
    ('AC-9 payer',             10000, 'ac090000-0000-4000-8000-000000000001',  10000),
    ('AC-9 payee 1',               0, 'ac090000-0000-4000-8000-000000000002',      0),
    ('AC-9 payee 2',               0, 'ac090000-0000-4000-8000-000000000003',      0),
    -- AC-10: $1,000.00 payer, 50 concurrent $100.00 requests.
    ('AC-10 payer',           100000, 'ac100000-0000-4000-8000-000000000001', 100000),
    ('AC-10 payee',                0, 'ac100000-0000-4000-8000-000000000002',      0),
    -- AC-11: A and B pay each other concurrently.
    ('AC-11 firm A',          100000, 'ac110000-0000-4000-8000-000000000001', 100000),
    ('AC-11 firm B',          100000, 'ac110000-0000-4000-8000-000000000002', 100000),
    -- AC-12: own history before the reconciliation of all firms.
    ('AC-12 payer',           100000, 'ac120000-0000-4000-8000-000000000001', 100000),
    ('AC-12 payee 1',              0, 'ac120000-0000-4000-8000-000000000002',      0),
    ('AC-12 payee 2',              0, 'ac120000-0000-4000-8000-000000000003',      0),
    -- AC-13: payee $1.00 below the balance limit ($90,000,000,000,000,000.00).
    ('AC-13 payer',           100000, 'ac130000-0000-4000-8000-000000000001', 100000),
    ('AC-13 payee (deny)', 8999999999999999900, 'ac130000-0000-4000-8000-000000000002',
                           8999999999999999900),
    -- AC-14: replay of a 201 (firms 01, 02) and of a 422 (firms 03, 04).
    ('AC-14 payer (201)',     100000, 'ac140000-0000-4000-8000-000000000001', 100000),
    ('AC-14 payee (201)',          0, 'ac140000-0000-4000-8000-000000000002',      0),
    ('AC-14 payer (422)',       1000, 'ac140000-0000-4000-8000-000000000003',   1000),
    ('AC-14 payee (422)',          0, 'ac140000-0000-4000-8000-000000000004',      0),
    -- AC-14a: key reused with another body.
    ('AC-14a payer',          100000, 'ac14a000-0000-4000-8000-000000000001', 100000),
    ('AC-14a payee',               0, 'ac14a000-0000-4000-8000-000000000002',      0),
    -- AC-14b: identical requests with one key in parallel.
    ('AC-14b payer',          100000, 'ac14b000-0000-4000-8000-000000000001', 100000),
    ('AC-14b payee',               0, 'ac14b000-0000-4000-8000-000000000002',      0),
    -- AC-15: error bodies.
    ('AC-15 payer',            10000, 'ac150000-0000-4000-8000-000000000001',  10000),
    ('AC-15 payee',                0, 'ac150000-0000-4000-8000-000000000002',      0);

COMMIT;
