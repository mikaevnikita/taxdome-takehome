"""AC-4 and AC-5: amount strings are converted exactly into cents; every other form is rejected
with 400 naming the field and has no effect.

AC-5 has one representative per class (an invalid string, a non-string type); every value
listed in AC-5 is covered by the unit and API tests.

Stored amounts, balances and stored idempotency keys are not exposed by the API (PRD Q-9), so
they are read with read-only queries through ``AUTOTEST_DB_URL``.
"""

from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

AC4_PAYER = "ac040000-0000-4000-8000-000000000001"
AC4_PAYEE = "ac040000-0000-4000-8000-000000000002"
AC5_PAYER = "ac050000-0000-4000-8000-000000000001"
AC5_PAYEE = "ac050000-0000-4000-8000-000000000002"
AMOUNT_ISSUE = "must be a string of dollars with at most two decimals, greater than zero"


def test_ac_4_amount_strings_are_stored_as_exact_cents(api: "Api", db: "Db") -> None:
    """AC-4 (FR-2): amounts "300", "5800.5", "1200.75", "0.01" are accepted and stored as
    30000, 580050, 120075 and 1 cents; the response shows them with two decimals."""
    # Given a payer with enough funds
    db.require_balances({AC4_PAYER: 1_000_000, AC4_PAYEE: 0})

    # When it pays the four amounts of AC-4
    response = api.post(
        api.body(
            AC4_PAYER,
            [
                api.payment("300", AC4_PAYEE, "a"),
                api.payment("5800.5", AC4_PAYEE, "b"),
                api.payment("1200.75", AC4_PAYEE, "c"),
                api.payment("0.01", AC4_PAYEE, "d"),
            ],
        ),
        api.new_key(),
    )

    # Then 201 with two-decimal amounts and the exact total
    body = api.assert_result(
        response,
        payer=AC4_PAYER,
        payments=[
            (AC4_PAYEE, "300.00", "a"),
            (AC4_PAYEE, "5800.50", "b"),
            (AC4_PAYEE, "1200.75", "c"),
            (AC4_PAYEE, "0.01", "d"),
        ],
        total="7301.26",
    )
    # and the payments are stored in exact cents
    ids = [item["id"] for item in body["payments"]]
    assert db.payments_of(AC4_PAYER) == [
        (ids[0], AC4_PAYEE, 30_000, "a"),
        (ids[1], AC4_PAYEE, 580_050, "b"),
        (ids[2], AC4_PAYEE, 120_075, "c"),
        (ids[3], AC4_PAYEE, 1, "d"),
    ]
    assert db.balance(AC4_PAYER) == 1_000_000 - 730_126
    assert db.balance(AC4_PAYEE) == 730_126


@pytest.mark.parametrize(
    ("amount", "issue"),
    [
        ("1.234", AMOUNT_ISSUE),
        (12, None),
    ],
    ids=[
        "three-decimals",
        "json-number",
    ],
)
def test_ac_5_rejects_an_invalid_amount_with_400_naming_the_field_and_changes_nothing(
    api: "Api", db: "Db", amount: Any, issue: str | None
) -> None:
    """AC-5 (FR-2, FR-3, FR-11): an invalid amount string or a JSON number -> 400
    ``invalid_request`` with one detail for ``payments[0].amount``; no balance, payment or
    ledger change, and the idempotency key is not consumed. The string form carries the
    contract's amount issue text."""
    # Given a payer with funds and a request whose only flaw is the amount
    before = db.state(AC5_PAYER, AC5_PAYEE)
    payment = api.payment(amount, AC5_PAYEE)
    key = api.new_key()

    # When it is sent
    response = api.post(api.body(AC5_PAYER, [payment]), key)

    # Then 400 naming the amount field
    api.assert_invalid(response, "payments[0].amount", issue)
    # and nothing changed; the key is not consumed
    assert db.state(AC5_PAYER, AC5_PAYEE) == before
    assert not db.key_is_stored(key)
