#!/bin/sh
# Invariant check after a load run (PRD NFR-6 last bullet, AC-12, AC-17). Run by
# loadtests/run.sh after every scenario; can also be run on its own while the load topology
# is up and idle:
#
#   sh loadtests/check_invariants.sh <out_dir> [since_bulk_payment_id] [since_utc_timestamp]
#
#   out_dir                 - run directory; read: <out_dir>/client/outcomes-*.tsv (written by
#                             the load generator); written: <out_dir>/invariants.txt
#   since_bulk_payment_id   - highest bulk_payments.id before the run (default 0)
#   since_utc_timestamp     - start of the run, for the database log scan (default: whole log)
#
# Checks (exit code 1 if any fails):
# 1. the service's reconciliation `python -m firm_payments.infrastructure.reconcile`
#    (balance = opening + ledger entries for every firm; entries of every bulk payment sum to
#    zero and the debit equals -total; sum of balances = sum of opening balances);
# 2. loadtests/invariants.sql as `autotest_reader` (SELECT only): balances in range, seed
#    intact, no partial writes, double entry per payment, idempotency outcomes consistent,
#    and the client's view of this run agrees with the database;
# 3. no deadlock reported in the database log since the run started;
# 4. every service of the topology is still running (no crashed or OOM-killed instance).
set -eu

cd "$(dirname "$0")/.."
OUT_DIR="${1:?usage: check_invariants.sh <out_dir> [since_bulk_payment_id] [since_utc_timestamp]}"
SINCE_ID="${2:-0}"
SINCE_TS="${3:-}"
ENV_FILE="${ENV_FILE:-scripts/local-dev.env}"
COMPOSE="docker compose --env-file $ENV_FILE -f loadtests/docker-compose.load.yml"
REPORT="$OUT_DIR/invariants.txt"
FAILED=0

mkdir -p "$OUT_DIR"
: > "$REPORT"
say() { echo "$*" | tee -a "$REPORT"; }

# 1. Reconciliation (the service's own module, as the service account).
say "== reconcile (firm_payments.infrastructure.reconcile)"
if RECONCILE=$($COMPOSE run --rm --no-deps -T reconcile 2>&1); then
    say "$RECONCILE"
    say "reconcile: OK"
else
    say "$RECONCILE"
    say "reconcile: FAILED"
    FAILED=1
fi

# 2. SQL invariants plus the client's outcomes of this run.
say "== invariants.sql (since bulk_payments.id > $SINCE_ID)"
SQL_OUT="$OUT_DIR/invariants-sql.txt"
{
    echo "CREATE TEMP TABLE client_outcomes (key text PRIMARY KEY, status integer NOT NULL);"
    echo "COPY client_outcomes FROM STDIN;"
    for file in "$OUT_DIR"/client/outcomes-*.tsv; do
        if [ -f "$file" ]; then cat "$file"; fi
    done
    printf '%s\n' '\.'
    cat loadtests/invariants.sql
    echo "SELECT 'info: client outcomes, status ' || status, count(*)"
    echo "FROM client_outcomes GROUP BY status ORDER BY status;"
} | $COMPOSE exec -T db psql -X -q -A -t -F '|' -v ON_ERROR_STOP=1 -v since_id="$SINCE_ID" \
        -U autotest_reader -d firm_payments > "$SQL_OUT" 2>&1 || {
    say "invariants.sql: psql failed"
    FAILED=1
}
tee -a "$REPORT" < "$SQL_OUT"
VIOLATED=$(awk -F '|' '$1 !~ /^info:/ && NF == 2 && $2 != "0" { n++ } END { print n + 0 }' "$SQL_OUT")
CHECKS=$(awk -F '|' '$1 !~ /^info:/ && NF == 2 { n++ } END { print n + 0 }' "$SQL_OUT")
if [ "$CHECKS" -eq 0 ] || [ "$VIOLATED" -ne 0 ]; then
    say "invariants.sql: FAILED ($VIOLATED of $CHECKS checks violated)"
    FAILED=1
else
    say "invariants.sql: OK ($CHECKS checks)"
fi

# 3. Deadlocks and lock timeouts from the database log.
say "== database log"
if [ -n "$SINCE_TS" ]; then
    DB_LOG=$($COMPOSE logs --no-color --since "$SINCE_TS" db 2>&1)
else
    DB_LOG=$($COMPOSE logs --no-color db 2>&1)
fi
DEADLOCKS=$(printf '%s\n' "$DB_LOG" | grep -c "deadlock detected" || true)
LOCK_TIMEOUTS=$(printf '%s\n' "$DB_LOG" | grep -c "canceling statement due to lock timeout" || true)
STATEMENT_TIMEOUTS=$(printf '%s\n' "$DB_LOG" | grep -c "canceling statement due to statement timeout" || true)
say "deadlocks: $DEADLOCKS, lock timeouts: $LOCK_TIMEOUTS, statement timeouts: $STATEMENT_TIMEOUTS"
if [ "$DEADLOCKS" -ne 0 ]; then
    say "deadlocks: FAILED"
    FAILED=1
fi

# 4. Every service still running.
say "== services"
RUNNING=$($COMPOSE ps --status running --services | sort | tr '\n' ' ')
say "running: $RUNNING"
for service in db app1 app2 app3 nginx; do
    if ! printf '%s\n' $RUNNING | grep -qx "$service"; then
        say "service $service: NOT RUNNING"
        FAILED=1
    fi
done

if [ "$FAILED" -eq 0 ]; then
    say "invariants: PASS"
else
    say "invariants: FAIL"
fi
exit "$FAILED"
