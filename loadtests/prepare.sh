#!/bin/sh
# Prepare the started load-test topology: apply the migrations, then seed 10,000 firms and
# snapshot their start balances into loadtest.start_balances (the reference of the balance
# check after every run). Called by `make load-up` after the containers are up and healthy.
# Repeatable (the seed and the snapshot are no-ops on an already seeded database). Exit code
# non-zero on any failure.
#
# Variables: ENV_FILE (default scripts/local-dev.env, LOCAL DEV ONLY values).
set -eu

cd "$(dirname "$0")/.."
ENV_FILE="${ENV_FILE:-scripts/local-dev.env}"
COMPOSE="docker compose --env-file $ENV_FILE -f loadtests/docker-compose.load.yml"

echo "prepare: migrations"
$COMPOSE run --rm --no-deps migrate

echo "prepare: seed (10,000 firms, start balance snapshot)"
$COMPOSE exec -T db sh -c 'psql -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d firm_payments' \
    < loadtests/seed.sql

echo "prepare: done"
