# PROJECT.md — Firm Payments

## Task
The task statement is [`docs/REQ.md`](docs/REQ.md) (verbatim transcription of the TaxDome
technical challenge "Firm Payments: Build a bulk payment service"; read-only). A web service
receives bulk payment requests from one firm: if the firm's balance covers all payments, record
them, debit the payer, credit each payee and answer 201; otherwise deny the whole request with 422.
The service runs as several load-balanced instances over one relational database.
Accepted requirements: [`docs/PRD.md`](docs/PRD.md). Design: [`docs/architecture.md`](docs/architecture.md).

## Domain notes
- Money: US dollars, stored as integer cents (`BIGINT`). Input amounts are strings with at most
  two decimals; output amounts always have two decimals.
- Given schema: `firms(id, name, balance_cents, uuid)`, `payments(id, payer_firm_id,
  payee_firm_id, amount_cents, description)`. Extended per PRD Q-6 (64-bit integers, native UUID,
  ledger, idempotency) — see `docs/architecture.md` section 5.
- Sample data and expected balances: `docs/REQ.md` → *Sample request*.
- Every request carries a mandatory `Idempotency-Key` (PRD FR-12).
- No authentication (PRD A-1), recorded as a high risk.

## Rule packs

Enable the packs from `rules/` that apply by keeping their import line (delete the others):

@rules/http-api.md
@rules/db-concurrency.md
@rules/money-ledger.md

## Approved stack

| Item | Choice | Approved |
|---|---|---|
| Language | Python 3.13, pinned by the `python:3.13-slim` Docker image | owner, 2026-12-04 |
| Database | PostgreSQL 17 (`postgres:17`) in Docker Compose | owner, 2026-12-04 |
| Web framework | FastAPI + Uvicorn (Pydantic v2) | owner, 2026-12-04 |
| DB access | SQLAlchemy 2.0 Core (no ORM) + psycopg 3 | owner, 2026-12-04 |
| Migrations | Alembic | owner, 2026-12-04 |
| Dependency manager | uv (`pyproject.toml` + `uv.lock`) | owner, 2026-12-04 |
| Tests | pytest, pytest-cov, pytest-timeout, httpx | owner, 2026-12-04 |
| Mutation testing | mutmut | owner, 2026-12-04 |
| Load tests | Locust; nginx (`nginx:1.27-alpine`) as load balancer | owner, 2026-12-04 |
| Security tooling | Trail of Bits plugins `insecure-defaults`, `sharp-edges`, `fp-check`, `static-analysis` | owner, 2026-12-04 |
| Lint and format | ruff (including the `S` security rules) | owner, 2026-12-04 |
| Type checking | mypy `--strict` | owner, 2026-12-04 |
| Architecture checks | import-linter (layer contracts from CLAUDE.md section 2) | owner, 2026-12-04 |
| Dependency audit | pip-audit | owner, 2026-12-04 |

## Commands
All commands run inside Docker on Python 3.13 via `make` (targets created in SETUP-1).

| Purpose | Command |
|---|---|
| Fast suite | `make test` → `docker compose run --rm dev uv run pytest -q` |
| Full gate | `make gate` → `ruff check`, `ruff format --check`, `mypy --strict src tests`, `lint-imports`, `pytest --cov=firm_payments --cov-branch` (report), `coverage report` with 100 % required for `firm_payments/domain` only, `pip-audit` |
| Mutation | `make mutation` → `mutmut run` (domain only), then `mutmut results`; score ≥ 60 % |
| Local start | `make up` → `docker compose up -d --build db app`, `make migrate`, `make seed` |
| Example request | `make sample` → `curl -sS -X POST localhost:8000/v1/bulk-payments -H 'Content-Type: application/json' -H "Idempotency-Key: $(uuidgen)" --data @scripts/sample_request.json` |
| Reconciliation | `make reconcile` → `python -m firm_payments.infrastructure.reconcile` (exit 1 on mismatch) |

## Autotests
- Runner and client: pytest + httpx; read-only DB checks via psycopg.
- Clean start: `make autotest-up` → `docker compose down -v`, `docker compose up -d --build`
  (db, 2 app instances, nginx), `make migrate`, load `autotests/fixtures.sql` as the database owner.
- `BASE_URL=http://localhost:8080` (nginx).
- `AUTOTEST_DB_URL=postgresql://autotest_reader:<local-dev password>@localhost:5432/firm_payments`
  (role with `SELECT` only).
- Run: `make autotest` → `uv run pytest autotests -q`.

## Load tests
- Tool: Locust, headless, `--csv` output, in its own container.
- Topology (`loadtests/docker-compose.load.yml`): nginx round robin → 3 app instances (1 Uvicorn worker,
  `cpus: 1`, `mem_limit: 512m` each) → PostgreSQL 17 (`cpus: 2`, `mem_limit: 2g`,
  `max_connections=100`); 10,000 seeded firms.
- Targets: PRD NFR-6 (300 req/s with 10 payments each, p95 ≤ 150 ms, p99 ≤ 400 ms, < 0.1 % 5xx and
  timeouts; hot-spot 50 users on one payer, p99 ≤ 2 s). 422 and 409 are not failures.
- After every run `make reconcile` must pass.
- Commands: `make load-up`, `make load-run SCENARIO=steady|hotspot`, `make load-down`.

## Deliverables
From `docs/REQ.md` → *What to deliver*:
1. Repository with the service: clone, install, run, send the sample request.
2. Commit history and raw, unedited AI logs (Claude Code transcripts from `~/.claude/projects/`
   exported unchanged to `ai-logs/`), naming the tools and where each fit.
3. `README.md` written as a pull request: solution and approach, issues, assumptions,
   improvements, how to run and verify; ending with the two questions (time spent, how proud).
