"""AC-2 and AC-3: the whole request is denied when the balance is one cent short, and accepted
when it covers the total exactly.

Balances, payments and ledger entries are not exposed by the API (PRD Q-9), so they are read
with read-only queries through ``AUTOTEST_DB_URL``.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

AC2_PAYER = "ac020000-0000-4000-8000-000000000001"
AC2_PAYEE = "ac020000-0000-4000-8000-000000000002"
AC3_PAYER = "ac030000-0000-4000-8000-000000000001"
AC3_PAYEE = "ac030000-0000-4000-8000-000000000002"


def test_ac_2_denies_whole_request_when_funds_are_one_cent_short(api: "Api", db: "Db") -> None:
    """AC-2 (FR-7, FR-11): $100.00 balance, payments totalling $100.01 -> 422
    ``insufficient_funds``; no payment, ledger entry or balance change."""
    # Given a payer with balance $100.00
    db.require_balances({AC2_PAYER: 10_000, AC2_PAYEE: 0})
    before = db.state(AC2_PAYER, AC2_PAYEE)

    # When it sends payments totalling $100.01 (the first alone would be covered)
    response = api.post(
        api.body(
            AC2_PAYER,
            [api.payment("60.00", AC2_PAYEE), api.payment("40.01", AC2_PAYEE)],
        ),
        api.new_key(),
    )

    # Then 422 insufficient_funds with the stable error body
    api.assert_error(response, 422, "insufficient_funds")
    # and nothing changed: balances, payments, ledger entries, bulk payments
    assert db.state(AC2_PAYER, AC2_PAYEE) == before
    assert before.payments == before.ledger_entries == before.bulk_payments == 0


def test_ac_3_accepts_payments_that_use_the_whole_balance(api: "Api", db: "Db") -> None:
    """AC-3 (FR-7, FR-8): $100.00 balance, payments totalling exactly $100.00 -> 201;
    payer balance $0.00, payee credited $100.00."""
    # Given a payer with balance $100.00
    db.require_balances({AC3_PAYER: 10_000, AC3_PAYEE: 0})

    # When it sends payments totalling exactly $100.00
    response = api.post(
        api.body(
            AC3_PAYER,
            [api.payment("99.99", AC3_PAYEE), api.payment("0.01", AC3_PAYEE)],
        ),
        api.new_key(),
    )

    # Then 201 with the total $100.00
    body = api.assert_result(
        response,
        payer=AC3_PAYER,
        payments=[
            (AC3_PAYEE, "99.99", "Autotest payment"),
            (AC3_PAYEE, "0.01", "Autotest payment"),
        ],
        total="100.00",
    )
    # and the payer has $0.00, the payee $100.00, ledger and balances agree
    assert db.balance(AC3_PAYER) == 0
    assert db.balance(AC3_PAYEE) == 10_000
    ids = [item["id"] for item in body["payments"]]
    assert db.ledger_of(body["bulk_payment_id"]) == [
        (AC3_PAYER, None, -10_000),
        (AC3_PAYEE, ids[0], 9_999),
        (AC3_PAYEE, ids[1], 1),
    ]
    assert db.unreconciled_firms(AC3_PAYER, AC3_PAYEE) == []
