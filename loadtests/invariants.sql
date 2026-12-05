-- Invariant checks after a load run (loadtests/check_invariants.sh), in addition to the
-- service's own reconciliation (firm balance = opening + entries, entries of each bulk payment
-- sum to zero and the debit equals -total, sum of balances conserved).
--
-- Read-only; run as `autotest_reader` (SELECT only). Expects:
--   :since_id         - highest bulk_payments.id before the run (0 on a fresh database);
--   client_outcomes   - temp table (key text, status int) with every fresh key the load
--                       generator sent in this run and the status it got (0 = timeout or
--                       connection error, -1 = in flight when the test stopped).
-- Prints one line per check: `<check>|<violations>`; every check must report 0.
-- References: rules/money-ledger.md, rules/db-concurrency.md.

-- No balance outside 0..limit (also a CHECK constraint; verified, not assumed).
SELECT 'balance_out_of_range', count(*)
FROM firms
WHERE balance_cents < 0 OR balance_cents > 9000000000000000000;

-- Seed intact: exactly the 10,000 load-test firms, none added or removed.
SELECT 'firm_count_differs_from_10000', abs(count(*) - 10000) FROM firms;

-- No partial writes: every bulk payment has at least one payment ...
SELECT 'bulk_payment_without_payments', count(*)
FROM bulk_payments b
WHERE NOT EXISTS (SELECT 1 FROM payments p WHERE p.bulk_payment_id = b.id);

-- ... its payments add up to its total and all have its payer.
SELECT 'bulk_total_differs_from_payments', count(*)
FROM bulk_payments b
JOIN (SELECT bulk_payment_id, sum(amount_cents) AS sum_cents
      FROM payments GROUP BY bulk_payment_id) p ON p.bulk_payment_id = b.id
WHERE p.sum_cents <> b.total_cents;

SELECT 'payment_payer_differs_from_bulk_payer', count(*)
FROM payments p
JOIN bulk_payments b ON b.id = p.bulk_payment_id
WHERE p.payer_firm_id <> b.payer_firm_id;

-- Double entry: exactly one debit per bulk payment, on the payer, for -total ...
WITH debits AS (
    SELECT bulk_payment_id, count(*) AS n, min(firm_id) AS firm_id, min(amount_cents) AS cents
    FROM ledger_entries WHERE payment_id IS NULL GROUP BY bulk_payment_id
)
SELECT 'bulk_payment_without_exactly_one_payer_debit', count(*)
FROM bulk_payments b
LEFT JOIN debits d ON d.bulk_payment_id = b.id
WHERE d.n IS DISTINCT FROM 1 OR d.firm_id <> b.payer_firm_id OR d.cents <> -b.total_cents;

-- ... and exactly one credit per payment, on its payee, for its amount, in its bulk payment.
WITH credits AS (
    SELECT payment_id, count(*) AS n, min(firm_id) AS firm_id, min(amount_cents) AS cents,
           min(bulk_payment_id) AS bulk_payment_id
    FROM ledger_entries WHERE payment_id IS NOT NULL GROUP BY payment_id
)
SELECT 'payment_without_exactly_one_matching_credit', count(*)
FROM payments p
LEFT JOIN credits c ON c.payment_id = p.id
WHERE c.n IS DISTINCT FROM 1 OR c.firm_id <> p.payee_firm_id OR c.cents <> p.amount_cents
   OR c.bulk_payment_id <> p.bulk_payment_id;

SELECT 'credit_entries_differ_from_payments',
       abs((SELECT count(*) FROM ledger_entries WHERE payment_id IS NOT NULL)
           - (SELECT count(*) FROM payments));

SELECT 'credit_entry_not_positive', count(*)
FROM ledger_entries WHERE payment_id IS NOT NULL AND amount_cents <= 0;

-- Idempotency: no key left claimed without an outcome (a half-done request) ...
SELECT 'idempotency_key_without_outcome', count(*)
FROM idempotency_keys WHERE outcome IS NULL;

-- ... every accepted outcome has its bulk payment, with the same uuid ...
SELECT 'accepted_outcome_without_its_bulk_payment', count(*)
FROM idempotency_keys k
WHERE k.outcome IS NOT NULL AND NOT (k.outcome ? 'code')
  AND NOT EXISTS (SELECT 1 FROM bulk_payments b
                  WHERE b.idempotency_key = k.key
                    AND b.uuid::text = k.outcome->>'bulk_payment_id');

-- ... and no bulk payment belongs to a denied (or missing) outcome.
SELECT 'bulk_payment_with_denied_outcome', count(*)
FROM bulk_payments b
JOIN idempotency_keys k ON k.key = b.idempotency_key
WHERE k.outcome IS NULL OR k.outcome ? 'code';

-- Client view vs database for this run (NFR-3: 201 only after commit; 4xx/5xx leave nothing).
SELECT 'client_201_not_committed', count(*)
FROM client_outcomes c
WHERE c.status = 201
  AND NOT EXISTS (SELECT 1 FROM bulk_payments b WHERE b.idempotency_key = c.key);

SELECT 'client_422_without_stored_denial', count(*)
FROM client_outcomes c
WHERE c.status = 422
  AND NOT EXISTS (SELECT 1 FROM idempotency_keys k
                  WHERE k.key = c.key AND k.outcome ? 'code');

SELECT 'client_failure_left_a_key_or_payment', count(*)
FROM client_outcomes c
WHERE c.status NOT IN (201, 422, 409, 0, -1)
  AND (EXISTS (SELECT 1 FROM idempotency_keys k WHERE k.key = c.key)
       OR EXISTS (SELECT 1 FROM bulk_payments b WHERE b.idempotency_key = c.key));

SELECT 'run_bulk_payment_unknown_to_client', count(*)
FROM bulk_payments b
WHERE b.id > :since_id
  AND NOT EXISTS (SELECT 1 FROM client_outcomes c
                  WHERE c.key = b.idempotency_key AND c.status IN (201, 0, -1));
