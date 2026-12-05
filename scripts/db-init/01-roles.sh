#!/bin/sh
# Runs once, on the first start of an empty postgres:17 data volume
# (/docker-entrypoint-initdb.d). Creates the login roles and the test database.
# Table grants are given by the migrations (migrations/versions/0001_*.py), which run as the
# database owner. Passwords come from the environment (scripts/local-dev.env, LOCAL DEV ONLY).
set -eu

: "${APP_DB_PASSWORD:?APP_DB_PASSWORD is required}"
: "${AUTOTEST_DB_PASSWORD:?AUTOTEST_DB_PASSWORD is required}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v app_password="$APP_DB_PASSWORD" \
     -v reader_password="$AUTOTEST_DB_PASSWORD" <<'SQL'
-- Service account: owns nothing, gets only the grants from the migrations.
CREATE ROLE app LOGIN PASSWORD :'app_password';
-- Black-box autotests: SELECT only (granted by the migrations).
CREATE ROLE autotest_reader LOGIN PASSWORD :'reader_password';
-- Integration tests use their own database in the same server.
CREATE DATABASE firm_payments_test;
SQL
