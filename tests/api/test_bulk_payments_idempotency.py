"""``POST /v1/bulk-payments`` replays a used key and rejects a reused one (AC-14, AC-14a).

The use case behaviour (replay without writes, conflict, concurrency) is tested in
``tests/unit/test_make_bulk_payment_replay.py`` and ``tests/integration/test_idempotent_replay.py``;
here one case per HTTP outcome proves the wiring and the contract:

- a replayed 201 has the same status and body as the first response, also when the body is
  formatted differently but parses to the same request (contract: "same (parsed) body");
- a replayed 422 has the same status and body;
- the key with another body -> 409 with exactly the contract ``Error`` body
  (``idempotency_key_conflict``, fixed message, no ``details``); nothing changes.
"""

import json
from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest

from firm_payments.domain.firm import Firm
from firm_payments.interface.schemas import ErrorResponse

if TYPE_CHECKING:
    from tests.api.conftest import Api

pytestmark = pytest.mark.integration

CreateFirms = Callable[..., tuple[Firm, ...]]
CONFLICT_BODY = {
    "error": {
        "code": "idempotency_key_conflict",
        "message": "This Idempotency-Key was already used with a different request.",
    }
}
"""The exact 409 body (contract ``Error``, example of the 409 response)."""


def reformatted(payer: Firm, payee: Firm) -> bytes:
    """The body of ``api.body(payer, ("300", payee, "Fees"))`` written differently: amount
    ``"300.00"``, upper-case uuids, keys in another order, extra whitespace."""
    return json.dumps(
        {
            "payments": [
                {
                    "description": "Fees",
                    "payee_firm_uuid": str(payee.uuid).upper(),
                    "amount": "300.00",
                }
            ],
            "payer_firm_uuid": str(payer.uuid).upper(),
        },
        indent=4,
    ).encode()


@pytest.mark.timeout(60)
@pytest.mark.parametrize("same_bytes", [True, False], ids=["same body", "same parsed body"])
def test_repeated_request_gets_the_first_201_body_again_and_money_moves_once(
    same_bytes: bool, create_firms: CreateFirms, api: "Api"
) -> None:
    """AC-14: the replay answers 201 with exactly the first body; the balances and every table
    are as after the first request."""
    # Given a request that was accepted
    payer, payee = create_firms(50_000, 0)
    key = api.new_key()
    first = api.post(api.body(payer, ("300", payee, "Fees")), key)
    assert first.status_code == 201, first.text
    after_first = api.db.table_counts()

    # When it is sent again with the same key (byte-identical or only formatted differently)
    if same_bytes:
        again = api.post(api.body(payer, ("300", payee, "Fees")), key)
    else:
        again = api.post(reformatted(payer, payee), key)

    # Then the response is the first one
    assert again.status_code == 201, again.text
    assert again.headers["content-type"] == "application/json"
    assert again.json() == first.json()
    # And no money moved again and no row was added
    assert api.db.balances(payer, payee) == [20_000, 30_000]
    assert api.db.table_counts() == after_first


@pytest.mark.timeout(60)
def test_repeated_denied_request_gets_the_same_422_body_and_nothing_changes(
    create_firms: CreateFirms, api: "Api"
) -> None:
    """AC-14: a stored denial is replayed with the same status and body."""
    # Given a request denied for insufficient funds
    payer, payee = create_firms(100, 0)
    key = api.new_key()
    body = api.body(payer, ("1.01", payee, "Too much"))
    first = api.post(body, key)
    assert first.status_code == 422, first.text
    after_first = api.db.table_counts()

    # When it is sent again with the same key
    again = api.post(body, key)

    # Then the same 422 body comes back and nothing changes
    assert again.status_code == 422, again.text
    assert again.headers["content-type"] == "application/json"
    assert again.json() == first.json()
    assert "retry-after" not in again.headers
    assert api.db.balances(payer, payee) == [100, 0]
    assert api.db.table_counts() == after_first


@pytest.mark.timeout(60)
def test_key_reused_with_another_body_gets_409_and_nothing_changes(
    create_firms: CreateFirms, api: "Api"
) -> None:
    """AC-14a: 409 with exactly the contract body; no balance, row or stored key changes; the
    original body still gets its 201 back."""
    # Given a key used by an accepted request
    payer, payee = create_firms(50_000, 0)
    key = api.new_key()
    original = api.body(payer, ("300", payee, "Fees"))
    first = api.post(original, key)
    assert first.status_code == 201, first.text
    after_first = api.db.table_counts()
    stored = api.db.stored_key(key)

    # When another body is sent with that key
    conflict = api.post(api.body(payer, ("300.01", payee, "Fees")), key)

    # Then the answer is exactly the contract's 409
    assert conflict.status_code == 409, conflict.text
    assert conflict.headers["content-type"] == "application/json"
    assert conflict.json() == CONFLICT_BODY
    ErrorResponse.model_validate(conflict.json())
    # And nothing changed
    assert api.db.balances(payer, payee) == [20_000, 30_000]
    assert api.db.table_counts() == after_first
    assert api.db.stored_key(key) == stored
    # And the original body still replays its result
    replay = api.post(original, key)
    assert replay.status_code == 201
    assert replay.json() == first.json()
