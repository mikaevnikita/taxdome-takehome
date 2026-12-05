# Autotests (black box)

Black-box tests of the running service: one test per scenario of
[`docs/architecture.md`](../docs/architecture.md) section 10, *Autotests*. They call the service
only through its HTTP API at `BASE_URL`: nginx, round robin over two app instances (`app`,
`app2`). They never import the service's code. The API has no read endpoints, so balances,
payments and stored requests are checked with read-only queries as `autotest_reader`, a role with
`SELECT` only. Stack: pytest, httpx, psycopg, pytest-timeout (the `dev` dependency group in
`pyproject.toml`, installed in the `dev` container).

## What is checked

| Scenario | Test |
|---|---|
| Sample request from the task → 201 and the balances from the task | `test_sample_request.py` |
| Insufficient funds → 422, balances unchanged | `test_insufficient_funds.py` |
| Invalid request → 400 | `test_invalid_request.py` |
| No `Idempotency-Key` → 400 | `test_missing_idempotency_key.py` |
| 50 concurrent requests from one payer over both instances → 10 × 201; balance check | `test_concurrent_requests_from_one_payer.py` |
| Repeat with the same key and content → same 201, money moved once | `test_repeat_with_same_key.py` |
| Same key, different content → 409 | `test_same_key_different_content.py` |
| Concurrent identical requests with one key over both instances → money moved once, same 201 everywhere | `test_concurrent_identical_requests.py` |

Every response is checked exactly: status, `Content-Type: application/json` and the whole body
(201 `BulkPaymentResult` with the exact key set, integer ids and two-decimal amounts; `Error`
bodies with their code, fixed message and, for 400, exactly one detail). The concurrent tests
send real parallel requests through nginx with a `ThreadPoolExecutor`, a per-future wait limit
and a `pytest.mark.timeout`.

## Balance check

Used by the money-moving tests (`docs/architecture.md` section 10): for every firm of the test,
`balance = start + Σ received − Σ paid` over `payments`, no balance is negative, and the sum of
their balances is unchanged. Starting balances come from `autotests/fixtures.sql`, which inserts
no payments, so every payment counted was made by the service.

## How to run

```sh
make autotest-up && make autotest && make autotest-down
```

- `make autotest-up`: `docker compose down -v`; db, app, app2 and nginx; migrations; loads
  `autotests/fixtures.sql` as the database owner.
- `make autotest`: `uv run pytest autotests -q -p no:cacheprovider` in the `dev` container.
- `make autotest-down`: `docker compose down -v`.

Run `make autotest-up` before every `make autotest`. The service cannot create firms and the
autotest role cannot write, so every test uses its own firms from `autotests/fixtures.sql` and
first checks they are at their starting balances; a second run on the same database fails that
check with a message asking for a fresh `make autotest-up`. The tests do not depend on each other
or on their order.

## Environment variables

Both are required; the `dev` container sets them (`docker-compose.yml`).

| Variable | Inside the compose network (`make autotest`) | From the host |
|---|---|---|
| `BASE_URL` | `http://nginx:8080` | `http://localhost:8080` |
| `AUTOTEST_DB_URL` | `postgresql://autotest_reader:<password>@db:5432/firm_payments` | same with `localhost:5432` |

The password is `AUTOTEST_DB_PASSWORD` in `scripts/local-dev.env` (local development only).
