#!/bin/sh
# Invariant check after a load run: the balance check and the stored data still hold.
# Run by loadtests/run.sh after every scenario; can also be run on its own while the load
# topology is up and idle:
#
#   sh loadtests/check_invariants.sh <out_dir> [since_payment_request_id] [since_utc_timestamp]
#
#   out_dir                   - run directory; read: <out_dir>/client/outcomes-*.tsv (written
#                               by the load generator, may be absent); written:
#                               <out_dir>/invariants.txt, <out_dir>/invariants-sql.txt
#   since_payment_request_id  - highest payment_requests.id before the run (default 0)
#   since_utc_timestamp       - start of the run, for the database log scan (default: whole log)
#
# Checks (exit code 1 if any fails):
# 1. loadtests/invariants.sql as `autotest_reader` (SELECT only): the balance check
#    (docs/architecture.md section 10) against the seeded start balances in
#    loadtest.start_balances - for every firm balance = start + received - paid, no negative
#    balance, sum of balances unchanged; payments linked to exactly one 201 request with the
#    same payer, 201 totals and response payments match the linked payments, no 422 request
#    has payments, no self-payment; and the client's view of this run agrees with the database;
# 2. no deadlock reported in the database log since the run started;
# 3. every service of the topology is still running (no crashed or OOM-killed instance).
set -eu

cd "$(dirname "$0")/.."
OUT_DIR="${1:?usage: check_invariants.sh <out_dir> [since_payment_request_id] [since_utc_timestamp]}"
SINCE_ID="${2:-0}"
SINCE_TS="${3:-}"
ENV_FILE="${ENV_FILE:-scripts/local-dev.env}"
COMPOSE="docker compose --env-file $ENV_FILE -f loadtests/docker-compose.load.yml"
REPORT="$OUT_DIR/invariants.txt"
FAILED=0

mkdir -p "$OUT_DIR"
: > "$REPORT"
say() { echo "$*" | tee -a "$REPORT"; }

# 1. Balance check, structural invariants and the client's outcomes of this run.
say "== invariants.sql (balance check; this run: payment_requests.id > $SINCE_ID)"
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

# 2. Deadlocks and lock timeouts from the database log.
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

# 3. Every service still running.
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
