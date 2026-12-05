#!/bin/sh
# Run one load scenario against the started topology (`make load-up`), then the invariant
# check. Called by `make load-run SCENARIO=steady|hotspot`.
#
#   sh loadtests/run.sh steady|hotspot
#
# Exit code 0 only when every performance target is met (Locust) AND every invariant holds
# (loadtests/check_invariants.sh). Variables (all optional; defaults = the full run) are listed
# in loadtests/README.md. Output directory: $LOAD_OUT_DIR, default
# loadtests/results/<scenario>-<UTC timestamp>/ (git-ignored by loadtests/.gitignore),
# containing:
#   locust_stats.csv, locust_stats_history.csv, locust_failures.csv, locust_exceptions.csv,
#   report.html, summary.json (thresholds and verdict), locust.log (console),
#   client/outcomes-<pid>.tsv (key and status of every request), invariants.txt,
#   docker-stats.txt (container CPU / memory during the run), service.log, db.log, run.env.
set -eu

cd "$(dirname "$0")/.."
SCENARIO="${1:-}"
ENV_FILE="${ENV_FILE:-scripts/local-dev.env}"
COMPOSE="docker compose --env-file $ENV_FILE -f loadtests/docker-compose.load.yml"
PROCESSES="${LOAD_PROCESSES:-4}"

case "$SCENARIO" in
    steady)
        USERS="${STEADY_USERS:-600}"
        RPS="${STEADY_RPS:-300}"
        RAMP_S="${STEADY_RAMP_S:-60}"
        DURATION_S="${STEADY_DURATION_S:-300}"
        SCENARIO_ENV="-e LOAD_USERS=$USERS -e LOAD_RPS=$RPS"
        ;;
    hotspot)
        USERS="${HOTSPOT_USERS:-50}"
        USER_RPS="${HOTSPOT_USER_RPS:-4}"
        RAMP_S="${HOTSPOT_RAMP_S:-10}"
        DURATION_S="${HOTSPOT_DURATION_S:-120}"
        SCENARIO_ENV="-e LOAD_USERS=$USERS -e LOAD_USER_RPS=$USER_RPS"
        ;;
    *)
        echo "usage: run.sh steady|hotspot" >&2
        exit 2
        ;;
esac

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT_DIR="${LOAD_OUT_DIR:-loadtests/results/$SCENARIO-$STAMP}"
mkdir -p "$OUT_DIR"
OUT_ABS=$(cd "$OUT_DIR" && pwd)
SPAWN_RATE=$(awk "BEGIN { print $USERS / $RAMP_S }")
RUN_TIME_S=$((RAMP_S + DURATION_S))

# Payment requests before the run: the invariant check compares only this run's requests with
# the client's outcomes (the balance check itself always covers every payment since the seed).
SINCE_ID=$($COMPOSE exec -T db psql -X -A -t -U autotest_reader -d firm_payments \
    -c "SELECT coalesce(max(id), 0) FROM payment_requests")
START_TS=$(date -u +%Y-%m-%dT%H:%M:%SZ)

cat > "$OUT_ABS/run.env" <<EOF
scenario=$SCENARIO
started_utc=$START_TS
users=$USERS
spawn_rate_per_s=$SPAWN_RATE
ramp_s=$RAMP_S
duration_s=$DURATION_S
run_time_s=$RUN_TIME_S
locust_processes=$PROCESSES
steady_rps=${RPS:-}
hotspot_user_rps=${USER_RPS:-}
since_payment_request_id=$SINCE_ID
commit=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)
EOF
echo "run: $SCENARIO, $USERS users, ramp ${RAMP_S}s, steady ${DURATION_S}s -> $OUT_DIR"

# Container CPU / memory during the run (docker stats streams until stopped).
CONTAINERS=$($COMPOSE ps -q db app1 app2 app3 nginx)
# shellcheck disable=SC2086
docker stats --format '{{.Name}} cpu={{.CPUPerc}} mem={{.MemUsage}} net={{.NetIO}}' \
    $CONTAINERS > "$OUT_ABS/docker-stats.txt" 2>&1 &
STATS_PID=$!

# Locust in its own container; --reset-stats drops the ramp (warm-up) from the measurements,
# thresholds are checked in the scenario's `quitting` listener (exit code 1 when missed).
# shellcheck disable=SC2086
{
    $COMPOSE run --rm --build --no-deps -T -v "$OUT_ABS:/out" -e LOAD_OUT_DIR=/out \
        $SCENARIO_ENV locust \
        locust -f "loadtests/$SCENARIO.py" --headless --host http://nginx:8080 \
        --processes "$PROCESSES" -u "$USERS" -r "$SPAWN_RATE" -t "${RUN_TIME_S}s" \
        --reset-stats --stop-timeout 15 --exit-code-on-error 0 --only-summary \
        --csv /out/locust --html /out/report.html && rc=0 || rc=$?
    echo "$rc" > "$OUT_ABS/locust.rc"
} 2>&1 | tee "$OUT_ABS/locust.log"
LOCUST_RC=$(cat "$OUT_ABS/locust.rc")
rm -f "$OUT_ABS/locust.rc"

kill "$STATS_PID" 2>/dev/null || true
# docker stats redraws the screen with ANSI escape sequences; keep plain lines (one block of
# lines per refresh, about every 2 s; Locust's stats history CSV has the timestamps).
tr -d '\033' < "$OUT_ABS/docker-stats.txt" | sed 's/\[[0-9;]*[HJK]//g' > "$OUT_ABS/docker-stats.tmp"
mv "$OUT_ABS/docker-stats.tmp" "$OUT_ABS/docker-stats.txt"
$COMPOSE logs --no-color --since "$START_TS" app1 app2 app3 nginx > "$OUT_ABS/service.log" 2>&1
$COMPOSE logs --no-color --since "$START_TS" db > "$OUT_ABS/db.log" 2>&1

if sh loadtests/check_invariants.sh "$OUT_DIR" "$SINCE_ID" "$START_TS"; then
    INVARIANTS_RC=0
else
    INVARIANTS_RC=1
fi

if [ "$LOCUST_RC" -eq 0 ]; then THRESHOLDS=PASS; else THRESHOLDS=FAIL; fi
if [ "$INVARIANTS_RC" -eq 0 ]; then INVARIANTS=PASS; else INVARIANTS=FAIL; fi
echo "run: $SCENARIO thresholds $THRESHOLDS, invariants $INVARIANTS -> $OUT_DIR"
if [ "$LOCUST_RC" -ne 0 ] || [ "$INVARIANTS_RC" -ne 0 ]; then
    exit 1
fi
