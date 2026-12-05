# Acceptance autotests (black box)

Black-box tests of the acceptance criteria in [`docs/PRD.md`](../docs/PRD.md). They call the
running service only through its HTTP API at `BASE_URL`: nginx, round robin over two app
instances (`app`, `app2`). They never import the service's code. The API has no read endpoints,
so balances, payments, ledger entries and stored keys are checked with read-only queries as
`autotest_reader`, a role with `SELECT` only. Stack: pytest + httpx, psycopg for the queries.

## How to run

```sh
make autotest-up     # docker compose down -v; db + app + app2 + nginx; migrate; load autotests/fixtures.sql
make autotest        # uv run pytest autotests -q -p no:cacheprovider, in the dev container
make autotest-down   # docker compose down -v
```

Run `make autotest-up` before every `make autotest`: tests that move money expect the fixture
firms' starting balances. Both variables are required; the `dev` container sets them:
`BASE_URL=http://nginx:8080` and
`AUTOTEST_DB_URL=postgresql://autotest_reader:<password>@db:5432/firm_payments`
(from the host: `localhost:8080` and `localhost:5432`; password in `scripts/local-dev.env`, local dev only).

## What is checked

- **Task sample** (AC-1): the request from the task gives the expected balances.
- **Funds** (AC-2, AC-3): one cent short denies the whole request; the exact balance is accepted.
- **Amounts and validation** (AC-4 … AC-6a): amounts stored as exact cents; one representative invalid amount string and JSON number, a non-JSON body, a body over 1 MiB through nginx and a missing `Idempotency-Key` get 400 and change nothing. The full validation tables are in the unit and API tests (`tests/`).
- **Business denials** (AC-7 … AC-9, AC-13): unknown firm, self-payment and a payee over the balance limit get 422; an unknown last payee records nothing from the request.
- **Concurrency** (AC-10, AC-11): parallel requests from one payer never overdraw it; payments in opposite directions all finish.
- **Idempotency across instances** (AC-14 … AC-14b): a replay returns the first answer, the same key with another body gets 409, parallel requests with one key move money once.
- **Ledger** (AC-12): every firm and ledger transaction reconciles after a history of requests.
- **Errors and operability** (AC-15, AC-16): deeply nested JSON, an unknown path (404) and a wrong method (405) get the stable error body without internals; every instance reports healthy.

## Last run

2026-12-04, commit `94a686d`: **PASS**, 24 passed, 0 failed.
