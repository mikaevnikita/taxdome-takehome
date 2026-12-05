"""Request validation in the interface layer (AC-5, AC-6).

``parse_command(body, content_type, idempotency_key)`` turns the raw request parts into a
``MakeBulkPaymentCommand`` or raises ``InvalidRequest`` whose ``details`` name every offending
input with a contract field path (api/openapi.yaml ``ErrorDetail``):

- ``body`` for a body over 1 MiB, invalid JSON or a JSON root that is not an object;
- ``Content-Type`` for a media type other than ``application/json`` (media type compared
  case-insensitively; the only parameter allowed is ``charset=utf-8``, also case-insensitive; a
  missing header is invalid);
- Pydantic locations rendered as ``payer_firm_uuid``, ``payments``, ``payments[1]``,
  ``payments[1].amount``; unknown fields by their own path (``memo``, ``payments[0].memo``);
- ``payments[i].amount`` for an amount rejected by ``parse_amount`` (contract issue text),
  ``payments[i].description`` for a description that is only whitespace.

Issues are fixed short texts that never echo the input. ``validation_details`` (Pydantic
location -> contract path) is exercised through ``parse_command`` on real ``ValidationError``
values, including a two-digit index. This module is the single validation matrix; the API tests
keep one representative per class. No database is needed.
"""

import json
from typing import Any
from uuid import UUID

import pytest

from firm_payments.application.dto import MakeBulkPaymentCommand
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder
from firm_payments.interface.errors import InvalidRequest
from firm_payments.interface.routes import MAX_BODY_BYTES, parse_command
from firm_payments.interface.schemas import ErrorDetail

KEY = "t3-unit-key"
JSON = "application/json"
PAYER = "3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"
PAYEE = "e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"
OTHER_PAYEE = "8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"
AMOUNT_ISSUE = "must be a string of dollars with at most two decimals, greater than zero"
"""The issue text of the contract's 400 example for an invalid amount."""
SENTINEL = "Zq9SentinelValue"
"""A distinctive marker placed in rejected inputs to prove they are never echoed."""


def payment(amount: Any = "10.00", payee: Any = PAYEE, description: Any = "Fees") -> dict[str, Any]:
    """One payment object of a request body."""
    return {"amount": amount, "payee_firm_uuid": payee, "description": description}


def body_of(payments: list[Any] | None = None, payer: Any = PAYER) -> dict[str, Any]:
    """A request body; three valid payments unless ``payments`` is given."""
    if payments is None:
        payments = [payment(), payment(), payment(payee=OTHER_PAYEE)]
    return {"payer_firm_uuid": payer, "payments": payments}


def encode(value: Any) -> bytes:
    """``value`` as UTF-8 JSON bytes."""
    return json.dumps(value).encode()


def rejected(
    body: bytes, content_type: str | None = JSON, key: str | None = KEY
) -> tuple[ErrorDetail, ...]:
    """Call ``parse_command``, expect ``InvalidRequest`` and return its details."""
    with pytest.raises(InvalidRequest) as caught:
        parse_command(body, content_type, key)
    details = caught.value.details
    assert isinstance(details, tuple)
    for detail in details:
        assert isinstance(detail, ErrorDetail)
        assert detail.issue.strip()
    return details


def fields(details: tuple[ErrorDetail, ...]) -> list[str]:
    """The field paths of ``details`` in order."""
    return [detail.field for detail in details]


# --- valid requests build the exact command ------------------------------------------------


def test_builds_the_command_with_exact_cents_uuids_and_descriptions_in_request_order() -> None:
    """AC-4: a valid body becomes a command with integer cents, parsed uuids and the
    descriptions exactly as sent (leading and trailing spaces kept)."""
    # Given a valid body with three payments, two to the same payee
    body = body_of(
        [
            payment("300", PAYEE, "First"),
            payment("5800.5", PAYEE.upper(), "  Second, padded  "),
            payment("0.01", OTHER_PAYEE, "Third"),
        ]
    )

    # When it is parsed
    command = parse_command(encode(body), JSON, KEY)

    # Then the command carries exactly the parsed values
    assert command == MakeBulkPaymentCommand(
        idempotency_key=KEY,
        payer_uuid=UUID(PAYER),
        orders=(
            PaymentOrder(payee_uuid=UUID(PAYEE), amount=Money(30_000), description="First"),
            PaymentOrder(
                payee_uuid=UUID(PAYEE), amount=Money(580_050), description="  Second, padded  "
            ),
            PaymentOrder(payee_uuid=UUID(OTHER_PAYEE), amount=Money(1), description="Third"),
        ),
    )


def test_accepts_the_limits_of_amount_description_and_payment_count() -> None:
    body = body_of(
        [payment("1000000000.00", PAYEE, "d" * 500)] + [payment("0.01", OTHER_PAYEE, "x")] * 999
    )

    command = parse_command(encode(body), JSON, KEY)

    assert len(command.orders) == 1000
    assert command.orders[0] == PaymentOrder(
        payee_uuid=UUID(PAYEE), amount=Money(100_000_000_000), description="d" * 500
    )
    assert command.orders[999].amount == Money(1)


def test_accepts_a_500_character_description_of_multi_byte_characters() -> None:
    """The limit counts characters, not bytes (500 x "é" is 1000 UTF-8 bytes)."""
    command = parse_command(encode(body_of([payment(description="é" * 500)])), JSON, KEY)

    assert command.orders[0].description == "é" * 500


def test_accepts_a_body_of_exactly_one_mebibyte() -> None:
    """The body limit is inclusive; a valid body padded with whitespace to exactly 1,048,576
    bytes is accepted."""
    raw = encode(body_of())
    padded = raw + b" " * (MAX_BODY_BYTES - len(raw))
    assert len(padded) == MAX_BODY_BYTES

    command = parse_command(padded, JSON, KEY)

    assert len(command.orders) == 3


# --- content type ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content_type",
    [
        pytest.param("application/json", id="plain"),
        pytest.param("application/json;charset=utf-8", id="charset without space"),
        pytest.param("APPLICATION/JSON; CHARSET=UTF-8", id="everything upper case"),
    ],
)
def test_accepts_the_json_media_type_in_any_case_with_an_optional_utf8_charset(
    content_type: str,
) -> None:
    """AC-6: ``application/json`` (any case), optionally ``charset=utf-8`` (any case), is
    accepted."""
    command = parse_command(encode(body_of()), content_type, KEY)

    assert command.payer_uuid == UUID(PAYER)


@pytest.mark.parametrize(
    "content_type",
    [
        pytest.param(None, id="missing"),
        pytest.param("text/plain", id="text plain"),
        pytest.param("application/jsonx", id="longer subtype"),
        pytest.param("application/json; charset=latin-1", id="charset latin-1"),
        pytest.param("application/json; boundary=x", id="other parameter"),
        pytest.param("application/json; charset=utf-8; foo=bar", id="charset plus other"),
    ],
)
def test_rejects_any_other_content_type_naming_the_header(content_type: str | None) -> None:
    """AC-6: any other media type, charset or parameter, or a missing header, is invalid; the
    single detail names ``Content-Type``."""
    details = rejected(encode(body_of()), content_type)

    assert fields(details) == ["Content-Type"]


def test_content_type_issue_does_not_echo_the_received_value() -> None:
    """The issue is a fixed text, not the received header."""
    details = rejected(encode(body_of()), f"text/{SENTINEL}")

    assert SENTINEL not in details[0].issue


# --- body: size, JSON syntax, root type ----------------------------------------------------


def test_rejects_a_body_one_byte_over_one_mebibyte_before_parsing_it() -> None:
    """AC-6: a body of 1,048,577 bytes is invalid even though it is valid JSON."""
    raw = encode(body_of())
    padded = raw + b" " * (MAX_BODY_BYTES + 1 - len(raw))

    details = rejected(padded)

    assert fields(details) == ["body"]


def test_rejects_an_oversized_body_that_is_not_even_json_as_too_large() -> None:
    """AC-6: the size check comes before parsing; 2 MiB of garbage is one ``body`` detail."""
    details = rejected(b"\xff" * (2 * MAX_BODY_BYTES))

    assert fields(details) == ["body"]


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"", id="empty body"),
        pytest.param(b"{", id="unterminated object"),
        pytest.param(b"\xff\xfe{}", id="not UTF-8"),
    ],
)
def test_rejects_a_body_that_is_not_json(raw: bytes) -> None:
    """AC-6: malformed JSON is one ``body`` detail."""
    assert fields(rejected(raw)) == ["body"]


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"[]", id="array"),
        pytest.param(b"null", id="null"),
        pytest.param(b'"text"', id="string"),
    ],
)
def test_rejects_a_json_root_that_is_not_an_object(raw: bytes) -> None:
    """AC-6: a JSON root other than an object is one ``body`` detail."""
    assert fields(rejected(raw)) == ["body"]


# --- schema: missing, null, wrong type, unknown, limits -------------------------------------

SCHEMA_CASES = [
    # root fields
    pytest.param({"payments": [payment()]}, ["payer_firm_uuid"], id="payer missing"),
    pytest.param(body_of(payer=None), ["payer_firm_uuid"], id="payer null"),
    pytest.param(body_of(payer=42), ["payer_firm_uuid"], id="payer number"),
    pytest.param(body_of(payer=True), ["payer_firm_uuid"], id="payer boolean"),
    pytest.param(body_of(payer=[PAYER]), ["payer_firm_uuid"], id="payer array"),
    pytest.param({"payer_firm_uuid": PAYER}, ["payments"], id="payments missing"),
    pytest.param({"payer_firm_uuid": PAYER, "payments": None}, ["payments"], id="payments null"),
    pytest.param(
        {"payer_firm_uuid": PAYER, "payments": payment()}, ["payments"], id="payments object"
    ),
    pytest.param({"payer_firm_uuid": PAYER, "payments": "x"}, ["payments"], id="payments string"),
    pytest.param(body_of([]), ["payments"], id="payments empty"),
    pytest.param(body_of([payment()] * 1001), ["payments"], id="1001 payments"),
    pytest.param({}, ["payer_firm_uuid", "payments"], id="empty object"),
    pytest.param({**body_of(), "memo": "x"}, ["memo"], id="unknown root field"),
    pytest.param({**body_of(), "total": "30.00"}, ["total"], id="client total is unknown"),
    # payment items
    pytest.param(body_of([payment(), None]), ["payments[1]"], id="payment null"),
    pytest.param(body_of([payment(), "x"]), ["payments[1]"], id="payment string"),
    pytest.param(body_of([payment(), [payment()]]), ["payments[1]"], id="payment array"),
    # amount types (AC-5: 12, true, null, missing)
    pytest.param(body_of([payment(12)]), ["payments[0].amount"], id="amount number"),
    pytest.param(body_of([payment(12.5)]), ["payments[0].amount"], id="amount float"),
    pytest.param(body_of([payment(True)]), ["payments[0].amount"], id="amount true"),
    pytest.param(body_of([payment(False)]), ["payments[0].amount"], id="amount false"),
    pytest.param(body_of([payment(None)]), ["payments[0].amount"], id="amount null"),
    pytest.param(body_of([payment(["1"])]), ["payments[0].amount"], id="amount array"),
    pytest.param(
        body_of([{"payee_firm_uuid": PAYEE, "description": "x"}]),
        ["payments[0].amount"],
        id="amount missing",
    ),
    pytest.param(
        body_of([payment(), payment("1" * 14)]), ["payments[1].amount"], id="amount 14 chars"
    ),
    pytest.param(
        body_of([payment("1000000000.001")]), ["payments[0].amount"], id="amount 14 chars decimals"
    ),
    # payee
    pytest.param(body_of([payment(payee=None)]), ["payments[0].payee_firm_uuid"], id="payee null"),
    pytest.param(body_of([payment(payee=7)]), ["payments[0].payee_firm_uuid"], id="payee number"),
    pytest.param(
        body_of([{"amount": "1", "description": "x"}]),
        ["payments[0].payee_firm_uuid"],
        id="payee missing",
    ),
    # description
    pytest.param(
        body_of([payment(description=None)]), ["payments[0].description"], id="description null"
    ),
    pytest.param(
        body_of([payment(description=5)]), ["payments[0].description"], id="description number"
    ),
    pytest.param(
        body_of([{"amount": "1", "payee_firm_uuid": PAYEE}]),
        ["payments[0].description"],
        id="description missing",
    ),
    pytest.param(
        body_of([payment(description="")]), ["payments[0].description"], id="description empty"
    ),
    pytest.param(
        body_of([payment(), payment(), payment(description="d" * 501)]),
        ["payments[2].description"],
        id="description 501 chars",
    ),
    pytest.param(
        body_of([payment(description="é" * 501)]),
        ["payments[0].description"],
        id="description 501 multi-byte chars",
    ),
    pytest.param(
        body_of([{**payment(), "memo": "x"}]), ["payments[0].memo"], id="unknown payment field"
    ),
    pytest.param(
        body_of([{**payment(), "currency": "USD"}]),
        ["payments[0].currency"],
        id="currency is unknown",
    ),
    pytest.param(
        body_of([payment()] * 11 + [payment(payee="x")]),
        ["payments[11].payee_firm_uuid"],
        id="two-digit index",
    ),
    # several errors are all reported, in body order
    pytest.param(
        body_of([payment(None), payment(), payment(payee="x", description="")], payer="x"),
        [
            "payer_firm_uuid",
            "payments[0].amount",
            "payments[2].payee_firm_uuid",
            "payments[2].description",
        ],
        id="four errors",
    ),
]


@pytest.mark.parametrize(("body", "expected_fields"), SCHEMA_CASES)
def test_rejects_missing_null_wrong_typed_unknown_and_out_of_limit_fields(
    body: dict[str, Any], expected_fields: list[str]
) -> None:
    """AC-5 / AC-6: strict schema; one detail per offending input with its path."""
    assert fields(rejected(encode(body))) == expected_fields


MALFORMED_UUIDS = [
    pytest.param("", id="empty"),
    pytest.param("3f1c9a2e7b4d4c1e9a552d8e6f0b7c41", id="no hyphens"),
    pytest.param("{3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41}", id="braces"),
    pytest.param("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c4", id="one digit short"),
    pytest.param("3f1c9a2g-7b4d-4c1e-9a55-2d8e6f0b7c41", id="non-hex letter"),
    pytest.param("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41\n", id="trailing newline"),
]


@pytest.mark.parametrize("value", MALFORMED_UUIDS)
def test_rejects_a_malformed_payer_uuid(value: str) -> None:
    """AC-6: the payer uuid must be a hyphenated hex UUID."""
    assert fields(rejected(encode(body_of(payer=value)))) == ["payer_firm_uuid"]


@pytest.mark.parametrize("value", MALFORMED_UUIDS)
def test_rejects_a_malformed_payee_uuid(value: str) -> None:
    """AC-6: every payee uuid must be a hyphenated hex UUID."""
    body = body_of([payment(), payment(payee=value)])

    assert fields(rejected(encode(body))) == ["payments[1].payee_firm_uuid"]


# --- amounts rejected by parse_amount (AC-5) -----------------------------------------------

AMOUNT_STRINGS = [
    pytest.param("0", id="zero"),
    pytest.param("1.234", id="three decimals"),
    pytest.param("\u0661\u0662", id="arabic-indic digits"),
    pytest.param("1000000000.01", id="one cent above the maximum"),
]


@pytest.mark.parametrize("amount", AMOUNT_STRINGS)
def test_rejects_an_invalid_amount_string_naming_the_payment_with_the_contract_issue(
    amount: str,
) -> None:
    """AC-5 / AC-9: the last payment's amount is invalid -> exactly one detail
    ``payments[2].amount`` with the contract's issue text."""
    body = body_of([payment(), payment(), payment(amount)])

    details = rejected(encode(body))

    assert details == (ErrorDetail(field="payments[2].amount", issue=AMOUNT_ISSUE),)


def test_reports_every_invalid_amount_in_payment_order() -> None:
    """One detail per offending amount, in request order."""
    body = body_of([payment("0"), payment("1"), payment("1.234"), payment("2")])

    details = rejected(encode(body))

    assert details == (
        ErrorDetail(field="payments[0].amount", issue=AMOUNT_ISSUE),
        ErrorDetail(field="payments[2].amount", issue=AMOUNT_ISSUE),
    )


@pytest.mark.parametrize(
    "description",
    [
        pytest.param(" ", id="one space"),
        pytest.param("\u2003 \u3000", id="unicode spaces"),
    ],
)
def test_rejects_a_description_that_is_only_whitespace(description: str) -> None:
    """AC-6: a description must not be only whitespace."""
    body = body_of([payment(), payment(description=description)])

    assert fields(rejected(encode(body))) == ["payments[1].description"]


@pytest.mark.parametrize(
    "description",
    [
        pytest.param("a\x00b", id="NUL in the middle"),
        pytest.param("a" * 499 + "\x00", id="NUL as the 500th character"),
    ],
)
def test_rejects_a_description_containing_a_nul_character(description: str) -> None:
    """AC-6 / AC-15: PostgreSQL text cannot store NUL (U+0000), so a description containing
    it is invalid input (400 naming the field), never a database error (500)."""
    # Given an otherwise valid body whose first description contains NUL
    body = body_of([payment(description=description), payment()])

    # When it is parsed
    details = rejected(encode(body))

    # Then exactly the description is named
    assert fields(details) == ["payments[0].description"]


def test_rejects_a_nul_character_in_the_description_of_the_second_payment() -> None:
    """AC-6: the NUL check covers every payment and names its index."""
    body = body_of([payment(description="Fine"), payment(description="Fees\x00 August"), payment()])

    assert fields(rejected(encode(body))) == ["payments[1].description"]


def test_nul_description_issue_is_a_fixed_text_that_does_not_echo_the_input() -> None:
    """The issue for a NUL description is the same for different inputs and contains none of
    them."""
    first = rejected(encode(body_of([payment(description=f"{SENTINEL}\x00one")])))
    second = rejected(encode(body_of([payment(description=f"two\x00{SENTINEL}")])))

    assert first[0].issue == second[0].issue
    assert SENTINEL not in first[0].issue
    assert "\x00" not in first[0].issue


def test_reports_an_invalid_amount_and_a_blank_description_in_payment_order() -> None:
    """Code-level checks report every offending input, by payment index."""
    body = body_of([payment("1.234"), payment(description="  "), payment()])

    assert fields(rejected(encode(body))) == ["payments[0].amount", "payments[1].description"]


# --- issues never echo the input -----------------------------------------------------------


def test_no_issue_echoes_the_rejected_values() -> None:
    """Issues are fixed texts; rejected values and Pydantic internals never appear in them."""
    # Given a body whose rejected values carry a sentinel
    body = {
        "payer_firm_uuid": f"{SENTINEL}-payer",
        "payments": [
            payment(f"1{SENTINEL}"),
            payment(payee=f"{SENTINEL}-payee"),
            payment(description=f"{SENTINEL}" + "x" * 500),
        ],
    }

    # When it is rejected
    details = rejected(encode(body))

    # Then every offending field is named, and no issue contains a value or library text
    assert fields(details) == [
        "payer_firm_uuid",
        "payments[0].amount",
        "payments[1].payee_firm_uuid",
        "payments[2].description",
    ]
    for detail in details:
        assert SENTINEL not in detail.issue
        assert "pydantic" not in detail.issue.lower()


def test_amount_issue_does_not_echo_the_rejected_amount() -> None:
    """The amount issue is the fixed contract text, whatever the rejected amount."""
    details = rejected(encode(body_of([payment("Zq9Sentinel")])))

    assert details == (ErrorDetail(field="payments[0].amount", issue=AMOUNT_ISSUE),)


# --- a key repeated within one JSON object (AC-15) ------------------------------------------

DUPLICATE_KEY = ErrorDetail(field="body", issue="duplicate key")
"""The single detail for a repeated key."""
INVALID_JSON = ErrorDetail(field="body", issue="must be valid JSON")
"""The detail for a body that is not valid JSON (also when it repeats a key)."""
PAYMENT_JSON = f'{{"amount": "10.00", "payee_firm_uuid": "{PAYEE}", "description": "Fees"}}'
"""One valid payment object as JSON text, for bodies that ``json.dumps`` cannot produce."""


def raw_body(payments: str = PAYMENT_JSON, root_extra: str = "") -> bytes:
    """A body written as JSON text: ``root_extra`` is inserted first in the root object."""
    return f'{{{root_extra}"payer_firm_uuid": "{PAYER}", "payments": [{payments}]}}'.encode()


DUPLICATE_KEY_BODIES = [
    pytest.param(
        raw_body(root_extra=f'"payer_firm_uuid": "{PAYER}", '),
        id="root key twice with the same value",
    ),
    pytest.param(
        raw_body(root_extra=f'"payer_firm_uuid": "{OTHER_PAYEE}", '),
        id="root key twice with different values",
    ),
    pytest.param(
        raw_body(root_extra=f'"payments": [{PAYMENT_JSON}], '),
        id="payments list twice",
    ),
    pytest.param(
        raw_body(
            f'{{"amount": "10.00", "amount": "99.00", "payee_firm_uuid": "{PAYEE}", '
            '"description": "Fees"}'
        ),
        id="amount twice in a payment",
    ),
    pytest.param(
        raw_body(
            f'{PAYMENT_JSON}, {{"amount": "1.00", "payee_firm_uuid": "{PAYEE}", '
            f'"payee_firm_uuid": "{OTHER_PAYEE}", "description": "Fees"}}'
        ),
        id="payee twice in the second payment",
    ),
    pytest.param(
        raw_body(
            f'{{"amount": "10.00", "payee_firm_uuid": "{PAYEE}", "description": "Fees", '
            '"description": "Fees"}'
        ),
        id="description twice with the same value",
    ),
    pytest.param(
        raw_body(root_extra='"memo": {"note": 1, "note": 2}, '),
        id="nested object inside an unknown field",
    ),
    pytest.param(
        raw_body(root_extra='"memo": [[{"a": {"b": 1, "b": 1}}]], '),
        id="object deep inside arrays",
    ),
    pytest.param(
        raw_body(
            f'{{"amount": "10.00", "\\u0061mount": "10.00", "payee_firm_uuid": "{PAYEE}", '
            '"description": "Fees"}'
        ),
        id="same key once escaped",
    ),
]


@pytest.mark.parametrize("raw", DUPLICATE_KEY_BODIES)
def test_rejects_a_key_repeated_within_any_json_object_with_one_body_detail(raw: bytes) -> None:
    """AC-15 / contract 400: a key repeated within one JSON object -- at the root, inside a
    payment, or in any nested object, even with equal values or written once with an escape --
    is rejected as exactly one detail ``{"field": "body", "issue": "duplicate key"}`` instead of
    the last value silently winning; no schema detail is added."""
    assert rejected(raw) == (DUPLICATE_KEY,)


def test_keys_that_differ_only_in_letter_case_are_not_duplicates() -> None:
    """Boundary: JSON keys are case-sensitive, so ``PAYER_FIRM_UUID`` next to
    ``payer_firm_uuid`` is not a repeated key; it is an unknown field named by its own path."""
    raw = raw_body(root_extra=f'"PAYER_FIRM_UUID": "{PAYER}", ')

    assert fields(rejected(raw)) == ["PAYER_FIRM_UUID"]


def test_the_same_key_in_different_objects_is_not_a_duplicate() -> None:
    """Boundary: every payment object has its own ``amount`` key; sibling objects and a nested
    object reusing a root key name are not repeats within one object."""
    # Given two payments with the same keys
    raw = raw_body(f"{PAYMENT_JSON}, {PAYMENT_JSON}")

    # When it is parsed
    command = parse_command(raw, JSON, KEY)

    # Then both payments are in the command
    assert command.orders == (
        PaymentOrder(payee_uuid=UUID(PAYEE), amount=Money(1_000), description="Fees"),
        PaymentOrder(payee_uuid=UUID(PAYEE), amount=Money(1_000), description="Fees"),
    )


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b'{"payer_firm_uuid": "x", "payer_firm_uuid": "y"', id="unterminated"),
        pytest.param(b'{"a": 1, "a": 2,}', id="trailing comma"),
        pytest.param(b"{'a': 1, 'a': 2}", id="single quotes"),
    ],
)
def test_invalid_json_with_a_repeated_key_still_gets_the_invalid_json_detail(raw: bytes) -> None:
    """A body that is not valid JSON keeps the existing detail ``{"field": "body", "issue":
    "must be valid JSON"}``, even if it repeats a key."""
    assert rejected(raw) == (INVALID_JSON,)


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"[" * 100_000 + b"]" * 100_000, id="100000 nested arrays"),
        pytest.param(b'{"a": ' * 50_000 + b"1" + b"}" * 50_000, id="50000 nested objects"),
    ],
)
def test_deeply_nested_json_under_the_size_limit_is_an_invalid_body_not_a_crash(
    raw: bytes,
) -> None:
    """The duplicate-key pre-check must not turn a deeply nested body (under 1 MiB) into an
    unexpected error (e.g. ``RecursionError``); it stays one ``body`` detail."""
    assert len(raw) <= MAX_BODY_BYTES

    assert fields(rejected(raw)) == ["body"]


def test_a_repeated_key_is_checked_after_the_content_type_and_the_body_size() -> None:
    """The content type and the size are checked first, so a body with a repeated key but a
    wrong content type, or over 1 MiB, gets those details."""
    duplicate = raw_body(root_extra=f'"payer_firm_uuid": "{PAYER}", ')
    oversized = duplicate + b" " * (MAX_BODY_BYTES + 1 - len(duplicate))

    assert fields(rejected(duplicate, "text/plain")) == ["Content-Type"]
    assert rejected(oversized) == (ErrorDetail(field="body", issue="must be at most 1 MiB"),)
