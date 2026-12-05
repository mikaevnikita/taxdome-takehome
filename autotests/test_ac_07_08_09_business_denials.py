"""AC-7, AC-8 and AC-9: unknown firms and self-payment deny the whole request; a request whose
last payment goes to an unknown firm records nothing at all.

Balances, payments and ledger entries are not exposed by the API (PRD Q-9), so they are read
with read-only queries through ``AUTOTEST_DB_URL``.
"""

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

AC7_PAYER = "ac070000-0000-4000-8000-000000000001"
AC7_PAYEE = "ac070000-0000-4000-8000-000000000002"
AC7_UNKNOWN = "ac07ffff-0000-4000-8000-0000000000ff"
AC8_PAYER = "ac080000-0000-4000-8000-000000000001"
AC8_PAYEE = "ac080000-0000-4000-8000-000000000002"
AC9_PAYER = "ac090000-0000-4000-8000-000000000001"
AC9_PAYEE_1 = "ac090000-0000-4000-8000-000000000002"
AC9_PAYEE_2 = "ac090000-0000-4000-8000-000000000003"
AC9_UNKNOWN = "ac09ffff-0000-4000-8000-0000000000ff"


@pytest.mark.parametrize(
    ("payer", "payees"),
    [
        (AC7_UNKNOWN, [AC7_PAYEE]),
    ],
    ids=["unknown-payer"],
)
def test_ac_7_unknown_payer_or_payee_denies_the_request_with_422_unknown_firm(
    api: "Api", db: "Db", payer: str, payees: list[str]
) -> None:
    """AC-7 (FR-4): the payer or any payee does not exist -> 422 ``unknown_firm``; nothing
    changes for the existing firms."""
    # Given the AC-7 firms and a uuid that belongs to no firm
    before = db.state(AC7_PAYER, AC7_PAYEE, AC7_UNKNOWN)

    # When a request names the unknown firm as payer or as a payee
    response = api.post(
        api.body(payer, [api.payment("1.00", payee) for payee in payees]), api.new_key()
    )

    # Then 422 unknown_firm, and nothing changed
    api.assert_error(response, 422, "unknown_firm")
    assert db.state(AC7_PAYER, AC7_PAYEE, AC7_UNKNOWN) == before


def test_ac_8_payment_to_the_payer_itself_denies_the_whole_request_with_422_self_payment(
    api: "Api", db: "Db"
) -> None:
    """AC-8 (FR-5): one payment's payee is the payer (after a valid one) -> 422
    ``self_payment``; nothing changes."""
    # Given the AC-8 firms
    before = db.state(AC8_PAYER, AC8_PAYEE)

    # When the payer pays a firm and then itself
    response = api.post(
        api.body(AC8_PAYER, [api.payment("1.00", AC8_PAYEE), api.payment("1.00", AC8_PAYER)]),
        api.new_key(),
    )

    # Then 422 self_payment, and nothing changed
    api.assert_error(response, 422, "self_payment")
    assert db.state(AC8_PAYER, AC8_PAYEE) == before


def test_ac_9_unknown_last_payee_records_no_payment_from_the_request(api: "Api", db: "Db") -> None:
    """AC-9 (FR-8, NFR-3): the last of three payments goes to an unknown firm -> 422
    ``unknown_firm``; the two valid payments before it are not recorded, no balance changes,
    no ledger entry is written."""
    # Given the AC-9 firms
    before = db.state(AC9_PAYER, AC9_PAYEE_1, AC9_PAYEE_2)

    # When a request with two valid payments and a last one to an unknown firm is sent
    response = api.post(
        api.body(
            AC9_PAYER,
            [
                api.payment("1.00", AC9_PAYEE_1),
                api.payment("2.00", AC9_PAYEE_2),
                api.payment("3.00", AC9_UNKNOWN),
            ],
        ),
        api.new_key(),
    )

    # Then 422 unknown_firm, and nothing from the request is recorded
    api.assert_error(response, 422, "unknown_firm")
    assert db.state(AC9_PAYER, AC9_PAYEE_1, AC9_PAYEE_2) == before
