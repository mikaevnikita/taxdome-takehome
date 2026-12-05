"""AC-15 and AC-16 as far as they are observable from outside.

AC-15: hostile inputs that could make a careless service fail internally get the stable 400
error body, and every error response, also for paths and methods outside the contract (404
``not_found``, 405 ``method_not_allowed`` with ``Allow``), is the contract ``Error`` body without
stack traces, SQL or driver messages. A real internal failure (500) cannot be provoked from
outside without changing the service; it is covered by ``tests/api/test_internal_errors.py``.

AC-16: a service started without required configuration cannot be observed through the running
topology (the Docker setup is fixed); refusing to start is covered by
``tests/unit/test_settings.py``. Observable here: the running instances report healthy through
the health check (NFR-8).

Balances and stored keys are read with read-only queries through ``AUTOTEST_DB_URL``, because
the API does not expose them (PRD Q-9).
"""

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

AC15_PAYER = "ac150000-0000-4000-8000-000000000001"
AC15_PAYEE = "ac150000-0000-4000-8000-000000000002"


HOSTILE: list[tuple[str, bytes, str]] = [
    # (id, body, field named in the 400 details)
    ("deeply-nested-json", b"[" * 100_000 + b"]" * 100_000, "body"),
]


@pytest.mark.parametrize(
    ("content", "field"), [case[1:] for case in HOSTILE], ids=[case[0] for case in HOSTILE]
)
def test_ac_15_hostile_input_gets_the_stable_400_body_without_internals(
    api: "Api", db: "Db", content: bytes, field: str
) -> None:
    """AC-15 (FR-11): pathological JSON nesting -> 400 with the stable error body naming the
    input (never a 500, a
    stack trace, SQL or a driver message); nothing changes and the key is not consumed."""
    # Given the AC-15 firms
    before = db.state(AC15_PAYER, AC15_PAYEE)
    key = api.new_key()

    # When a hostile request is sent
    response = api.post_raw(content, {"Content-Type": "application/json", "Idempotency-Key": key})

    # Then the stable 400 body names the input and reveals nothing internal
    api.assert_invalid(response, field)
    assert db.state(AC15_PAYER, AC15_PAYEE) == before
    assert not db.key_is_stored(key)


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        # (method, path, (status, code, Allow header or None))
        ("GET", "/v1/bulk-payments", (405, "method_not_allowed", "POST")),
        ("POST", "/v1/no-such-endpoint", (404, "not_found", None)),
    ],
    ids=["wrong-method", "unknown-path"],
)
def test_ac_15_errors_outside_the_contract_paths_still_have_the_stable_error_body(
    api: "Api", method: str, path: str, expected: tuple[int, str, str | None]
) -> None:
    """AC-15 (FR-11 "every response has a stable machine-readable body"; contract responses
    ``NotFound`` and ``MethodNotAllowed``): an unknown path -> 404 ``not_found``; a method the
    path does not support -> 405 ``method_not_allowed`` with the ``Allow`` header listing the
    supported method. The body is exactly the contract ``Error`` body with the fixed message and
    reveals nothing internal."""
    # Given the running service
    # When a request goes to a method or path the contract does not define
    status, code, allow = expected
    response = api.client.request(method, path, headers={"Idempotency-Key": api.new_key()})

    # Then the exact status and the exact contract error body, without internals
    api.assert_error(response, status, code)
    api.assert_no_internals(response)
    # And a 405 names the supported method in the Allow header
    if allow is not None:
        assert response.headers["allow"] == allow, response.headers


def test_ac_16_every_running_instance_reports_healthy(api: "Api") -> None:
    """AC-16 / NFR-8 (observable part): the instances behind the load balancer answer
    ``GET /health`` with 200 ``{"status": "ok"}``. Several calls go round robin over both
    instances. Refusing to start without configuration is covered by unit tests."""
    # Given the service started from a clean checkout with its configuration
    # When the health check is called on each instance (round robin)
    responses = [api.client.get("/health") for _ in range(4)]

    # Then every call is healthy, with exactly the contract body
    for response in responses:
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert response.json() == {"status": "ok"}
