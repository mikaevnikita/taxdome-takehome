"""AC-6 and AC-6a: malformed requests and requests without a valid Idempotency-Key get 400
naming the offending input and have no effect.

One representative per equivalence class named by the AC; the full validation table is
covered by the unit and API tests. Balances, payments and stored
idempotency keys are not exposed by the API (PRD Q-9), so they are read with read-only queries
through ``AUTOTEST_DB_URL``.
"""

import json
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

AC6_PAYER = "ac060000-0000-4000-8000-000000000001"
AC6_PAYEE = "ac060000-0000-4000-8000-000000000002"
AC6A_PAYER = "ac06a000-0000-4000-8000-000000000001"
AC6A_PAYEE = "ac06a000-0000-4000-8000-000000000002"
ONE_MIB = 1_048_576


def _valid() -> dict[str, Any]:
    """A request of AC-6 that would succeed ($1.00 from the AC-6 payer)."""
    return {
        "payer_firm_uuid": AC6_PAYER,
        "payments": [{"amount": "1.00", "payee_firm_uuid": AC6_PAYEE, "description": "ok"}],
    }


def _oversized() -> bytes:
    """The valid request padded with JSON whitespace to just over 1 MiB."""
    valid = json.dumps(_valid()).encode()
    return valid + b" " * (ONE_MIB + 1 - len(valid))


CASES: list[tuple[str, bytes, str, str]] = [
    # (id, body, content type, field named in the 400 details)
    ("not-json", b'{"payer_firm_uuid": ', "application/json", "body"),
    ("body-over-1-mib", _oversized(), "application/json", "body"),
]


@pytest.mark.parametrize(
    ("content", "content_type", "field"),
    [case[1:] for case in CASES],
    ids=[case[0] for case in CASES],
)
def test_ac_6_rejects_a_malformed_request_with_400_and_changes_nothing(
    api: "Api", db: "Db", content: bytes, content_type: str, field: str
) -> None:
    """AC-6 (FR-3, NFR-5): a body that is not JSON, or a body over 1 MiB sent through the load
    balancer -> 400 ``invalid_request`` naming the input; no balance, payment or ledger change;
    the idempotency key is not consumed."""
    # Given the AC-6 firms and a request with exactly one flaw
    before = db.state(AC6_PAYER, AC6_PAYEE)
    key = api.new_key()

    # When it is sent with a valid Idempotency-Key
    response = api.post_raw(content, {"Content-Type": content_type, "Idempotency-Key": key})

    # Then 400 naming the offending input
    api.assert_invalid(response, field)
    # and nothing changed; the key is not consumed
    assert db.state(AC6_PAYER, AC6_PAYEE) == before
    assert not db.key_is_stored(key)


@pytest.mark.parametrize(
    "key",
    [None],
    ids=["missing"],
)
def test_ac_6a_request_without_a_valid_idempotency_key_gets_400_and_is_not_processed(
    api: "Api", db: "Db", key: str | bytes | None
) -> None:
    """AC-6a (FR-3, FR-12): an otherwise valid request without an Idempotency-Key -> 400
    naming ``Idempotency-Key``; no payment, ledger entry or balance change. The same request
    with a valid key then succeeds, so the key was the only flaw."""
    # Given an otherwise valid request that would succeed
    body = json.dumps(
        {
            "payer_firm_uuid": AC6A_PAYER,
            "payments": [{"amount": "1.00", "payee_firm_uuid": AC6A_PAYEE, "description": "k"}],
        }
    ).encode()
    before = db.state(AC6A_PAYER, AC6A_PAYEE)
    headers: dict[str, str | bytes] = {"Content-Type": "application/json"}
    if key is not None:
        headers["Idempotency-Key"] = key

    # When it is sent without a key
    response = api.post_raw(body, headers)

    # Then 400 naming the key, and nothing changed
    api.assert_invalid(response, "Idempotency-Key")
    assert db.state(AC6A_PAYER, AC6A_PAYEE) == before

    # When the same request is sent with a valid key, Then it is accepted
    accepted = api.post_raw(
        body, {"Content-Type": "application/json", "Idempotency-Key": api.new_key()}
    )
    assert accepted.status_code == 201, accepted.text
    assert db.balance(AC6A_PAYER) == dict(before.balances)[AC6A_PAYER] - 100
