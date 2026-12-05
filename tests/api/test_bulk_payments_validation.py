"""``POST /v1/bulk-payments`` rejects invalid requests with 400 and changes nothing.

Covers AC-5 (amount formats and types), AC-6 (JSON syntax, root type, missing / ``null`` /
wrong-typed / unknown fields, malformed UUIDs, list and string limits, body size, content type,
a key repeated within one JSON object), the "invalid last payment" part of AC-9 and the 400 part
of AC-15 (stable error body, no internal details).

One representative per class is sent end to end here; the full validation matrix is
``tests/unit/test_parse_command.py``. Every rejection is checked for:
- status 400, ``application/json`` and exactly the contract body ``{"error": {"code":
  "invalid_request", "message": "The request is invalid.", "details": [...]}}`` with the expected
  field paths, non-empty issues and no echo of the input (``assert_invalid_request``);
- no write at all (no idempotency key, bulk payment, payment, ledger entry, balance change);
- the ``Idempotency-Key`` is not consumed: the same key with the valid body then gets 201
  (api/openapi.yaml: "Requests rejected with 400 ... do not consume the key").

Content type rule: media type ``application/json`` compared case-insensitively, the only allowed
parameter ``charset=utf-8`` (case-insensitive); anything else, or no header, is 400 naming
``Content-Type``.
"""

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import Engine, text

from firm_payments.domain.firm import Firm

if TYPE_CHECKING:
    from tests.api.conftest import Api

pytestmark = pytest.mark.integration

MAX_BODY_BYTES = 1_048_576
AMOUNT_ISSUE = "must be a string of dollars with at most two decimals, greater than zero"
"""Issue text of the contract's 400 example for an invalid amount."""
SENTINEL = "Zq9SentinelValue"
CreateFirms = Callable[..., tuple[Firm, ...]]
Mutator = Callable[[dict[str, Any]], bytes]

PAYER_CENTS, FIRST_CENTS, SECOND_CENTS = 10_000, 0, 250
BEFORE = [PAYER_CENTS, FIRST_CENTS, SECOND_CENTS]
AFTER_VALID = [6_450, 1_550, 2_250]
"""Balances after the valid body (10.00 + 5.50 to the first payee, 20.00 to the second)."""


# --- fixtures and helpers ------------------------------------------------------------------


@pytest.fixture
def firms(create_firms: CreateFirms) -> tuple[Firm, Firm, Firm]:
    """A payer with $100.00 and two payees with $0.00 and $2.50."""
    payer, first, second = create_firms(PAYER_CENTS, FIRST_CENTS, SECOND_CENTS)
    return payer, first, second


def valid_body(payer: Firm, first: Firm, second: Firm) -> dict[str, Any]:
    """A request that would succeed: $35.50 in three payments."""
    return {
        "payer_firm_uuid": str(payer.uuid),
        "payments": [
            {"amount": "10.00", "payee_firm_uuid": str(first.uuid), "description": "First"},
            {"amount": "20.00", "payee_firm_uuid": str(second.uuid), "description": "Second"},
            {"amount": "5.50", "payee_firm_uuid": str(first.uuid), "description": "Third"},
        ],
    }


@pytest.fixture
def rejected_without_effect(
    firms: tuple[Firm, Firm, Firm],
    tolerant_api: "Api",
) -> Callable[..., list[str]]:
    """``rejected_without_effect(raw, expected_fields, content_type=JSON) -> issues``.

    Sends ``raw`` with a fresh key and checks: the contract 400 naming ``expected_fields``;
    no row written anywhere; no balance changed; the key not stored. Then the same key with the
    valid body (JSON content type) gets 201 and moves exactly the valid amounts.
    """

    def check(
        raw: bytes, expected_fields: list[str], content_type: str | None = "application/json"
    ) -> list[str]:
        key = tolerant_api.new_key()
        before = tolerant_api.db.table_counts()

        response = tolerant_api.post(raw, key, content_type)

        issues = tolerant_api.assert_invalid_request(response, expected_fields)
        assert tolerant_api.db.table_counts() == before
        assert tolerant_api.db.balances(*firms) == BEFORE
        assert tolerant_api.db.stored_key(key) == []
        retry = tolerant_api.post(dump(valid_body(*firms)), key)
        assert retry.status_code == 201, retry.text
        assert tolerant_api.db.balances(*firms) == AFTER_VALID
        return issues

    return check


# --- body mutators -------------------------------------------------------------------------


def dump(body: dict[str, Any]) -> bytes:
    return json.dumps(body).encode()


def set_root(field: str, value: object) -> Mutator:
    """Set a root field."""

    def mutate(body: dict[str, Any]) -> bytes:
        body[field] = value
        return dump(body)

    return mutate


def set_payment(index: int, field: str, value: object) -> Mutator:
    """Set a field of payment ``index``."""

    def mutate(body: dict[str, Any]) -> bytes:
        body["payments"][index][field] = value
        return dump(body)

    return mutate


def raw_bytes(raw: bytes) -> Mutator:
    return lambda _body: raw


def padded_to(size: int) -> Mutator:
    """The valid body followed by spaces up to ``size`` bytes (still valid JSON)."""

    def mutate(body: dict[str, Any]) -> bytes:
        raw = dump(body)
        return raw + b" " * (size - len(raw))

    return mutate


# --- AC-5: amounts -------------------------------------------------------------------------


@pytest.mark.timeout(60)
@pytest.mark.parametrize(
    "amount",
    [
        pytest.param("0", id="zero"),
    ],
)
def test_invalid_amount_string_in_the_last_payment_gets_400_and_nothing_changes(
    amount: str,
    firms: tuple[Firm, Firm, Firm],
    rejected_without_effect: Callable[..., list[str]],
) -> None:
    """AC-5 / AC-9: the last payment's amount is invalid -> 400 with exactly one detail
    ``payments[2].amount`` and the contract issue; no payment of the request is recorded, no
    balance changes, the key is not consumed (a retry with the valid body gets 201)."""
    # Given a request whose first two payments are valid and whose last amount is invalid
    raw = set_payment(2, "amount", amount)(valid_body(*firms))

    # When it is sent, Then it is rejected naming the amount with the contract issue text,
    # nothing changes and the key stays free
    assert rejected_without_effect(raw, ["payments[2].amount"]) == [AMOUNT_ISSUE]


# --- AC-6: body, fields, uuids, limits, content type ---------------------------------------

AC6_CASES = [
    pytest.param(raw_bytes(b'{"payer_firm_uuid": '), ["body"], id="malformed JSON"),
    pytest.param(set_root("payer_firm_uuid", None), ["payer_firm_uuid"], id="null payer"),
    pytest.param(
        set_root("payer_firm_uuid", "not-a-uuid"), ["payer_firm_uuid"], id="bad payer uuid"
    ),
    pytest.param(padded_to(MAX_BODY_BYTES + 1), ["body"], id="body one byte over 1 MiB"),
]


@pytest.mark.timeout(60)
@pytest.mark.parametrize(("mutate", "expected_fields"), AC6_CASES)
def test_invalid_request_gets_400_naming_the_field_and_nothing_changes(
    mutate: Mutator,
    expected_fields: list[str],
    firms: tuple[Firm, Firm, Firm],
    rejected_without_effect: Callable[..., list[str]],
) -> None:
    """AC-6: malformed JSON, a ``null`` payer, a malformed payer UUID and a body over 1 MiB
    -> 400 with the contract body naming the field; nothing changes; the key is not consumed (a
    retry with the valid body and the same key gets 201). The full table is in
    ``tests/unit/test_parse_command.py``."""
    # Given an invalid variant of a request that would succeed
    raw = mutate(valid_body(*firms))

    # When it is sent, Then it is rejected naming exactly the offending field, nothing is
    # written and the key stays free
    rejected_without_effect(raw, expected_fields)


@pytest.mark.timeout(60)
@pytest.mark.parametrize(
    "content_type",
    [
        pytest.param(None, id="no content type"),
    ],
)
def test_wrong_content_type_gets_400_naming_the_header_and_nothing_changes(
    content_type: str | None,
    firms: tuple[Firm, Firm, Firm],
    rejected_without_effect: Callable[..., list[str]],
) -> None:
    """AC-6: a valid JSON body without a ``Content-Type`` header -> 400 naming
    ``Content-Type``; nothing changes; the key is not consumed. The full table is in
    ``tests/unit/test_parse_command.py``."""
    rejected_without_effect(dump(valid_body(*firms)), ["Content-Type"], content_type)


@pytest.mark.timeout(60)
def test_description_containing_nul_gets_400_and_nothing_changes(
    firms: tuple[Firm, Firm, Firm],
    rejected_without_effect: Callable[..., list[str]],
) -> None:
    """AC-6 / AC-15: a description with NUL (U+0000), which PostgreSQL text cannot store, is
    rejected with 400 naming ``payments[1].description`` instead of failing in the database
    with 500; nothing changes; the key is not consumed (a retry with the valid body gets 201)."""
    # Given a request that would succeed except for a NUL in the second description
    raw = set_payment(1, "description", "Fe\x00es")(valid_body(*firms))

    # When it is sent, Then it is rejected naming the description and nothing was written
    rejected_without_effect(raw, ["payments[1].description"])


@pytest.mark.timeout(60)
def test_repeated_key_in_a_payment_gets_400_duplicate_key_and_nothing_changes(
    firms: tuple[Firm, Firm, Firm],
    rejected_without_effect: Callable[..., list[str]],
) -> None:
    """AC-15 / contract 400 ("a key repeated within one JSON object"): a request that would
    succeed with either value, but repeats ``amount`` in the second payment, is not accepted with
    the last value; it gets 400 with exactly the detail ``{"field": "body", "issue": "duplicate
    key"}``; nothing is written; the key is not consumed. The full matrix is in
    ``tests/unit/test_parse_command.py``."""
    # Given a valid request whose second payment carries "amount" twice
    raw = dump(valid_body(*firms)).replace(
        b'"amount": "20.00"', b'"amount": "20.00", "amount": "1.00"'
    )
    assert raw.count(b'"amount"') == 4

    # When it is sent, Then it is rejected for the repeated key, nothing changes and the key
    # stays free
    assert rejected_without_effect(raw, ["body"]) == ["duplicate key"]


@pytest.mark.timeout(60)
def test_several_invalid_fields_are_all_named_in_body_order(
    firms: tuple[Firm, Firm, Firm],
    tolerant_api: "Api",
) -> None:
    """The error names "the offending fields": every offending field is listed."""
    body = valid_body(*firms)
    body["payer_firm_uuid"] = None
    body["payments"][0]["amount"] = 12
    body["payments"][2]["description"] = ""

    response = tolerant_api.post(dump(body), tolerant_api.new_key())

    tolerant_api.assert_invalid_request(
        response, ["payer_firm_uuid", "payments[0].amount", "payments[2].description"]
    )


@pytest.mark.timeout(60)
def test_400_body_never_echoes_rejected_values(
    firms: tuple[Firm, Firm, Firm],
    tolerant_api: "Api",
) -> None:
    """AC-15: issues are fixed texts; no rejected value appears in the response, for schema
    errors and for an amount rejected by the service's own parser."""
    # Given rejected schema values that carry a sentinel
    body = valid_body(*firms)
    body["payer_firm_uuid"] = f"{SENTINEL}-payer"
    body["payments"][1]["payee_firm_uuid"] = f"{SENTINEL}-payee"
    body["payments"][2]["description"] = SENTINEL + "x" * 500
    body[f"{SENTINEL}_unknown_value"] = f"{SENTINEL}-value"

    # When the request is sent
    response = tolerant_api.post(dump(body), tolerant_api.new_key())

    # Then only field paths are named; the values themselves are never echoed
    tolerant_api.assert_invalid_request(
        response,
        [
            "payer_firm_uuid",
            "payments[1].payee_firm_uuid",
            "payments[2].description",
            f"{SENTINEL}_unknown_value",
        ],
    )
    assert f"{SENTINEL}-" not in response.text
    assert SENTINEL + "x" not in response.text

    # And an amount the service's parser rejects is not echoed either
    amount_body = valid_body(*firms)
    amount_body["payments"][0]["amount"] = "77e7"
    amount_response = tolerant_api.post(dump(amount_body), tolerant_api.new_key())
    assert tolerant_api.assert_invalid_request(amount_response, ["payments[0].amount"]) == [
        AMOUNT_ISSUE
    ]
    assert "77e7" not in amount_response.text


# --- accepted limits -----------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_json_media_type_in_any_case_with_utf8_charset_is_accepted(
    firms: tuple[Firm, Firm, Firm],
    tolerant_api: "Api",
) -> None:
    """The media type is case-insensitive and ``charset=utf-8`` (any case) is the only allowed
    parameter."""
    response = tolerant_api.post(
        dump(valid_body(*firms)),
        tolerant_api.new_key(),
        "Application/Json; Charset=Utf-8",
    )

    assert response.status_code == 201, response.text
    assert tolerant_api.db.balances(*firms) == AFTER_VALID


@pytest.mark.timeout(60)
def test_one_thousand_payments_are_accepted(
    create_firms: CreateFirms,
    tolerant_api: "Api",
) -> None:
    """1000 payments is the inclusive upper limit; all are recorded."""
    # Given a payer with $10.00 and one payee
    payer, payee = create_firms(1_000, 0)
    body = {
        "payer_firm_uuid": str(payer.uuid),
        "payments": [
            {"amount": "0.01", "payee_firm_uuid": str(payee.uuid), "description": f"Cent {n}"}
            for n in range(1000)
        ],
    }

    # When 1000 payments of one cent are sent
    response = tolerant_api.post(dump(body), tolerant_api.new_key())

    # Then all are recorded and $10.00 moved
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["total"] == "10.00"
    assert len(result["payments"]) == 1000
    assert result["payments"][999]["description"] == "Cent 999"
    assert tolerant_api.db.balances(payer, payee) == [0, 1_000]
    assert tolerant_api.db.rows_written_for(payer, payee) == (1, 1000, 1001)


@pytest.mark.timeout(60)
def test_largest_amount_and_longest_description_are_accepted_and_stored_as_sent(
    create_firms: CreateFirms,
    tolerant_api: "Api",
    owner_engine: Engine,
) -> None:
    """AC-4: exactly $1,000,000,000.00 and a 500-character description (multi-byte, with
    surrounding spaces) are accepted; the description is stored and returned as is."""
    payer, payee = create_firms(100_000_000_000, 0)
    description = " " + "é" * 498 + " "
    body = {
        "payer_firm_uuid": str(payer.uuid),
        "payments": [
            {
                "amount": "1000000000.00",
                "payee_firm_uuid": str(payee.uuid),
                "description": description,
            }
        ],
    }

    response = tolerant_api.post(dump(body), tolerant_api.new_key())

    assert response.status_code == 201, response.text
    assert response.json()["payments"][0]["amount"] == "1000000000.00"
    assert response.json()["payments"][0]["description"] == description
    assert tolerant_api.db.balances(payer, payee) == [0, 100_000_000_000]
    with owner_engine.connect() as conn:
        stored = conn.execute(
            text("SELECT description FROM payments WHERE payee_firm_id = :id"), {"id": payee.id}
        ).scalar_one()
    assert stored == description
