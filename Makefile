# Every command runs inside Docker on Python 3.13.
# Local-dev credentials: scripts/local-dev.env (LOCAL DEV ONLY).

ENV_FILE ?= scripts/local-dev.env
COMPOSE := docker compose --env-file $(ENV_FILE)
DEV := $(COMPOSE) run --rm dev
DB_OWNER_PSQL := $(COMPOSE) exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d firm_payments'
DB_FIRM_COUNT := $(COMPOSE) exec -T db sh -c 'psql -tA -v ON_ERROR_STOP=1 -U "$$POSTGRES_USER" -d firm_payments -c "SELECT count(*) FROM firms"'

# Load-test topology (written in the perf phase under loadtests/).
LOAD_COMPOSE := docker compose --env-file $(ENV_FILE) -f loadtests/docker-compose.load.yml
SCENARIO ?= steady

.PHONY: help build lock test gate lint format typecheck archcheck coverage audit mutation \
        up down migrate seed sample logs \
        autotest-up autotest autotest-down load-up load-run load-down

help:
	@echo "test | gate | mutation | up | down | migrate | seed | sample | lock"
	@echo "autotest-up | autotest | autotest-down | load-up | load-run SCENARIO=steady|hotspot | load-down"

## --- Images and dependencies -----------------------------------------------------------
build:
	$(COMPOSE) build app dev

# Re-resolve uv.lock inside the pinned image (after an approved dependency change).
lock:
	$(COMPOSE) run --rm --no-deps --build dev uv lock

## --- Quality ---------------------------------------------------------------------------
test:
	$(DEV) uv run pytest -q

lint:
	$(DEV) uv run ruff check .
	$(DEV) uv run ruff format --check .

format:
	$(DEV) uv run ruff format .
	$(DEV) uv run ruff check --fix .

typecheck:
	$(DEV) uv run mypy --strict src tests

archcheck:
	$(DEV) uv run lint-imports

coverage:
	$(DEV) sh -c 'set -e; \
		uv run pytest -q --cov=firm_payments --cov-branch --cov-report=term-missing; \
		uv run coverage report --include="*/firm_payments/domain/*" --fail-under=100'

audit:
	$(DEV) uv run pip-audit --strict --progress-spinner off

gate:
	$(DEV) sh -c 'set -e; \
		uv run ruff check .; \
		uv run ruff format --check .; \
		uv run mypy --strict src tests; \
		uv run lint-imports; \
		uv run pytest -q --cov=firm_payments --cov-branch --cov-report=term-missing; \
		uv run coverage report --include="*/firm_payments/domain/*" --fail-under=100; \
		uv run pip-audit --strict --progress-spinner off'

mutation:
	$(DEV) sh -c 'uv run mutmut run --max-children 1 && uv run mutmut results'

## --- Local service ---------------------------------------------------------------------
up:
	$(COMPOSE) up -d --build db app
	$(MAKE) migrate
	$(MAKE) seed

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f app

migrate:
	$(DEV) uv run alembic upgrade head

# The seed is the task's INSERT unchanged (explicit ids), so it runs on an empty `firms` only.
seed:
	@count=$$($(DB_FIRM_COUNT)) || exit 1; \
	if [ "$$count" = "0" ]; then \
		$(DB_OWNER_PSQL) < scripts/seed_sample.sql; \
	else \
		echo "firms is not empty: seed skipped (it runs on a fresh database)"; \
	fi

sample:
	curl -sS -X POST localhost:8000/v1/bulk-payments -H 'Content-Type: application/json' -H "Idempotency-Key: $$(uuidgen)" --data @scripts/sample_request.json
	@echo

## --- Acceptance autotests (autotests/) -------------------------------------
autotest-up:
	$(COMPOSE) down -v
	$(COMPOSE) up -d --build --wait db app app2 nginx
	$(MAKE) migrate
	$(DB_OWNER_PSQL) < autotests/fixtures.sql

autotest:
	$(DEV) uv run pytest autotests -q -p no:cacheprovider

autotest-down:
	$(COMPOSE) down -v

## --- Load tests (loadtests/) --------------
load-up:
	$(LOAD_COMPOSE) down -v
	$(LOAD_COMPOSE) up -d --build --wait
	sh loadtests/prepare.sh

load-run:
	sh loadtests/run.sh $(SCENARIO)

load-down:
	$(LOAD_COMPOSE) down -v
