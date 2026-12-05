"""``parse_command`` rejects every invalid request with 400 details.

docs/architecture.md section 10, "parse_command rejects (one table)". Each row names the
offending inputs by their contract field path (api/openapi.yaml ``ErrorDetail.field``) in body
order. The function is pure, so a rejection cannot change anything; the API test shows the
wiring once. Amount string formats are tabled in ``tests/unit/domain/test_money.py``; one row
here proves that a ``parse_amount`` rejection names the payment's field.
"""

import json
from typing import Any

import pytest

from firm_payments.interface.errors import InvalidRequest
from firm_payments.interface.routes import MAX_BODY_BYTES, parse_command

KEY = "unit-key_1"
JSON = "application/json"
PAYER = "3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"
PAYEE = "e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"


def payment(amount: Any = "10.00", payee: Any = PAYEE, description: Any = "Fees") -> dict[str, Any]:
    """One payment object of a request body."""
    return {"amount": amount, "payee_firm_uuid": payee, "description": description}


def body(payments: Any = None, payer: Any = PAYER, **extra: Any) -> bytes:
    """A JSON request body; one valid payment unless ``payments`` is given."""
    value = {"payer_firm_uuid": payer, "payments": [payment()] if payments is None else payments}
    return json.dumps({**value, **extra}).encode()


def without(key: str) -> dict[str, Any]:
    """A valid payment without ``key``."""
    return {name: value for name, value in payment().items() if name != key}


VALID = body()
DUPLICATE_KEY = (
    f'{{"payer_firm_uuid": "{PAYER}", "payer_firm_uuid": "{PAYER}", "payments": '
    f'[{{"amount": "10.00", "payee_firm_uuid": "{PAYEE}", "description": "Fees"}}]}}'
).encode()
"""Valid except that a key is repeated; last-wins parsing would accept it."""


@pytest.mark.parametrize(
    ("raw", "key", "fields"),
    [
        pytest.param(b"{", KEY, ["body"], id="not JSON"),
        pytest.param(b"[]", KEY, ["body"], id="not an object"),
        pytest.param(
            json.dumps({"payments": [payment()]}).encode(),
            KEY,
            ["payer_firm_uuid"],
            id="missing top-level field",
        ),
        pytest.param(body(payer=None), KEY, ["payer_firm_uuid"], id="null top-level field"),
        pytest.param(body(payments="x"), KEY, ["payments"], id="wrong-typed top-level field"),
        pytest.param(body(memo="x"), KEY, ["memo"], id="unknown top-level field"),
        pytest.param(
            body([without("amount")]),
            KEY,
            ["payments[0].amount"],
            id="missing payment field (amount)",
        ),
        pytest.param(
            body([payment(payee=None)]),
            KEY,
            ["payments[0].payee_firm_uuid"],
            id="null payment field",
        ),
        pytest.param(
            body([payment(description=5)]),
            KEY,
            ["payments[0].description"],
            id="wrong-typed payment field",
        ),
        pytest.param(
            body([{**payment(), "memo": "x"}]),
            KEY,
            ["payments[0].memo"],
            id="unknown payment field",
        ),
        pytest.param(
            body([payment(), payment(12)]), KEY, ["payments[1].amount"], id="amount as number"
        ),
        pytest.param(body([payment(True)]), KEY, ["payments[0].amount"], id="amount as boolean"),
        pytest.param(body([payment(None)]), KEY, ["payments[0].amount"], id="amount null"),
        pytest.param(
            body([payment(), payment("1.234")]),
            KEY,
            ["payments[1].amount"],
            id="amount string rejected by parse_amount",
        ),
        pytest.param(
            body(payer="3f1c9a2e7b4d4c1e9a552d8e6f0b7c41"),
            KEY,
            ["payer_firm_uuid"],
            id="malformed payer UUID",
        ),
        pytest.param(
            body([payment(payee="not-a-uuid")]),
            KEY,
            ["payments[0].payee_firm_uuid"],
            id="malformed payee UUID",
        ),
        pytest.param(body([]), KEY, ["payments"], id="empty payment list"),
        pytest.param(body([payment()] * 1001), KEY, ["payments"], id="1001 payments"),
        pytest.param(
            body([payment(description="")]),
            KEY,
            ["payments[0].description"],
            id="description empty",
        ),
        pytest.param(
            body([payment(description=" \t ")]),
            KEY,
            ["payments[0].description"],
            id="description whitespace only",
        ),
        pytest.param(
            body([payment(description="d" * 501)]),
            KEY,
            ["payments[0].description"],
            id="description 501 characters",
        ),
        pytest.param(
            VALID + b" " * (MAX_BODY_BYTES + 1 - len(VALID)), KEY, ["body"], id="body over 1 MiB"
        ),
        pytest.param(DUPLICATE_KEY, KEY, ["body"], id="duplicate JSON key"),
        pytest.param(VALID, None, ["Idempotency-Key"], id="missing Idempotency-Key"),
        pytest.param(VALID, "", ["Idempotency-Key"], id="empty Idempotency-Key"),
        pytest.param(VALID, "has space", ["Idempotency-Key"], id="Idempotency-Key bad character"),
        pytest.param(VALID, "k" * 65, ["Idempotency-Key"], id="Idempotency-Key 65 characters"),
    ],
)
def test_parse_command_rejects_invalid_requests_naming_the_offending_fields(
    raw: bytes, key: str | None, fields: list[str]
) -> None:
    """The request is rejected with ``InvalidRequest`` whose details name
    exactly the offending inputs, each with a non-empty fixed issue."""
    # When the raw request parts are parsed
    with pytest.raises(InvalidRequest) as caught:
        parse_command(raw, JSON, key)

    # Then exactly the offending inputs are named
    assert [detail.field for detail in caught.value.details] == fields
    assert all(detail.issue.strip() for detail in caught.value.details)
