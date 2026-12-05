-- Balance check and structural invariants after a load run (loadtests/check_invariants.sh).
-- Reference: docs/architecture.md section 10 "Balance check" (per-firm check from known
-- starting balances after every load run).
--
-- Read-only; run as `autotest_reader` (SELECT only). Expects:
--   loadtest.start_balances - the seeded balances, taken once by loadtests/seed.sql before
--                             any payment existed;
--   :since_id               - highest payment_requests.id before this run (0 on a fresh database);
--   client_outcomes         - temp table (key text, status int) with every fresh key the load
--                             generator sent in this run and the status it got (0 = timeout or
--                             connection error, -1 = in flight when the test stopped).
-- Prints one line per check: `<check>|<violations>`; every check must report 0. Lines starting
-- with `info:` are context only.

-- ---- Balance check -----------------------------------------------------------------------

-- Per firm: balance = start + sum received - sum paid, over all payments since the seed.
WITH received AS (
    SELECT payee_firm_id AS firm_id, sum(amount_cents) AS cents FROM payments GROUP BY 1
), paid AS (
    SELECT payer_firm_id AS firm_id, sum(amount_cents) AS cents FROM payments GROUP BY 1
)
SELECT 'balance_differs_from_start_plus_received_minus_paid', count(*)
FROM firms f
JOIN loadtest.start_balances s ON s.firm_id = f.id
LEFT JOIN received r ON r.firm_id = f.id
LEFT JOIN paid p ON p.firm_id = f.id
WHERE f.balance_cents
      <> s.balance_cents + coalesce(r.cents, 0) - coalesce(p.cents, 0);

-- Every firm has a start balance and every start balance has its firm (no firm added or removed).
SELECT 'firm_without_start_balance', count(*)
FROM firms f
WHERE NOT EXISTS (SELECT 1 FROM loadtest.start_balances s WHERE s.firm_id = f.id);

SELECT 'start_balance_without_firm', count(*)
FROM loadtest.start_balances s
WHERE NOT EXISTS (SELECT 1 FROM firms f WHERE f.id = s.firm_id);

SELECT 'firm_count_differs_from_10000', abs(count(*) - 10000) FROM firms;

-- Sum of all balances unchanged (cents of difference; must be 0).
SELECT 'sum_of_balances_changed_by_cents',
       abs((SELECT sum(balance_cents) FROM firms)
           - (SELECT sum(balance_cents) FROM loadtest.start_balances));

-- No balance below zero or above the limit (also CHECK / code; verified, not assumed).
SELECT 'balance_negative', count(*) FROM firms WHERE balance_cents < 0;

SELECT 'balance_over_limit', count(*) FROM firms WHERE balance_cents > 9000000000000000000;

-- ---- Payments and their requests ----------------------------------------------------------

SELECT 'payment_self_payment', count(*) FROM payments WHERE payer_firm_id = payee_firm_id;

SELECT 'payment_amount_not_positive', count(*) FROM payments WHERE amount_cents <= 0;

-- Every payment is linked to exactly one request (payment_id is the link's key, so "at most
-- one" holds by construction; "at least one" is checked) ...
SELECT 'payment_without_request_link', count(*)
FROM payments p
WHERE NOT EXISTS (SELECT 1 FROM payment_request_payments l WHERE l.payment_id = p.id);

-- ... and that request was accepted (201) and has the payment's payer.
SELECT 'payment_linked_to_request_not_201', count(*)
FROM payment_request_payments l
JOIN payment_requests r ON r.id = l.payment_request_id
WHERE r.status_code <> 201;

SELECT 'payment_payer_differs_from_request_payer', count(*)
FROM payment_request_payments l
JOIN payment_requests r ON r.id = l.payment_request_id
JOIN payments p ON p.id = l.payment_id
WHERE p.payer_firm_id <> r.payer_firm_id;

-- A denied request (422) moved no money: no linked payments.
SELECT 'request_422_with_payments', count(*)
FROM payment_requests r
WHERE r.status_code = 422
  AND EXISTS (SELECT 1 FROM payment_request_payments l WHERE l.payment_request_id = r.id);

-- An accepted request (201) has payments (no partial or empty write) ...
SELECT 'request_201_without_payments', count(*)
FROM payment_requests r
WHERE r.status_code = 201
  AND NOT EXISTS (SELECT 1 FROM payment_request_payments l WHERE l.payment_request_id = r.id);

-- ... whose sum equals the total stored in its response (AmountOut: "<dollars>.<2 digits>",
-- so removing the dot gives cents) ...
SELECT 'request_201_total_differs_from_payments', count(*)
FROM payment_requests r
JOIN (SELECT l.payment_request_id, sum(p.amount_cents) AS cents
      FROM payment_request_payments l JOIN payments p ON p.id = l.payment_id
      GROUP BY l.payment_request_id) s ON s.payment_request_id = r.id
WHERE r.status_code = 201
  AND s.cents <> replace(r.response->>'total', '.', '')::bigint;

-- ... whose response names the payer ...
SELECT 'request_201_response_payer_differs', count(*)
FROM payment_requests r
JOIN firms f ON f.id = r.payer_firm_id
WHERE r.status_code = 201
  AND r.response->>'payer_firm_uuid' IS DISTINCT FROM f.uuid::text;

-- ... and whose response lists exactly its linked payments (same ids and amounts).
SELECT 'request_201_response_payments_differ', count(*)
FROM payment_requests r
WHERE r.status_code = 201
  AND (jsonb_array_length(r.response->'payments')
       <> (SELECT count(*) FROM payment_request_payments l WHERE l.payment_request_id = r.id)
       OR EXISTS (
           SELECT 1
           FROM jsonb_array_elements(r.response->'payments') AS item
           WHERE NOT EXISTS (
               SELECT 1
               FROM payment_request_payments l
               JOIN payments p ON p.id = l.payment_id
               WHERE l.payment_request_id = r.id
                 AND p.id = (item->>'id')::bigint
                 AND p.amount_cents = replace(item->>'amount', '.', '')::bigint)));

-- ---- Client view of this run vs the database (201 only after commit) ----------------------

-- Every 201 the client saw is stored as an accepted request with that key.
SELECT 'client_201_not_stored_as_201', count(*)
FROM client_outcomes c
WHERE c.status = 201
  AND NOT EXISTS (SELECT 1 FROM payment_requests r
                  WHERE r.idempotency_key = c.key AND r.status_code = 201);

-- Every 422 the client saw is stored as a denial (all load-test firms exist, so no
-- unstored unknown-payer denial is expected).
SELECT 'client_422_not_stored_as_422', count(*)
FROM client_outcomes c
WHERE c.status = 422
  AND NOT EXISTS (SELECT 1 FROM payment_requests r
                  WHERE r.idempotency_key = c.key AND r.status_code = 422);

-- A failure (400, 5xx incl. 503, other) left nothing behind. Timeouts (0) and in-flight (-1)
-- are ambiguous and only counted below.
SELECT 'client_failure_left_a_request', count(*)
FROM client_outcomes c
WHERE c.status NOT IN (201, 422, 409, 0, -1)
  AND EXISTS (SELECT 1 FROM payment_requests r WHERE r.idempotency_key = c.key);

-- Every request stored during this run was sent by the client and not answered as a failure.
SELECT 'run_request_unknown_to_client', count(*)
FROM payment_requests r
WHERE r.id > :since_id
  AND NOT EXISTS (SELECT 1 FROM client_outcomes c
                  WHERE c.key = r.idempotency_key AND c.status IN (201, 422, 0, -1));

-- ---- Context ----------------------------------------------------------------------------
SELECT 'info: payment_requests in this run, status ' || status_code, count(*)
FROM payment_requests WHERE id > :since_id GROUP BY status_code ORDER BY status_code;

SELECT 'info: payments total', count(*) FROM payments;

SELECT 'info: sum of start balances (cents)', sum(balance_cents) FROM loadtest.start_balances;

SELECT 'info: sum of balances now (cents)', sum(balance_cents) FROM firms;
