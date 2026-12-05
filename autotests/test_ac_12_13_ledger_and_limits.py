"""AC-12 and AC-13: the ledger reconciles for every firm, and a payee may never be pushed over
the balance limit.

The ledger and balances are not exposed by the API (PRD Q-9); the reconciliation of AC-12 is
the same check as ``make reconcile``, run here as read-only queries through
``AUTOTEST_DB_URL`` over every firm and every ledger transaction in the database.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

AC12_PAYER = "ac120000-0000-4000-8000-000000000001"
AC12_PAYEE_1 = "ac120000-0000-4000-8000-000000000002"
AC12_PAYEE_2 = "ac120000-0000-4000-8000-000000000003"
AC13_PAYER = "ac130000-0000-4000-8000-000000000001"
AC13_PAYEE_DENY = "ac130000-0000-4000-8000-000000000002"
NEAR_LIMIT_CENTS = 8_999_999_999_999_999_900


def test_ac_12_after_a_history_of_requests_every_firm_and_ledger_transaction_reconciles(
    api: "Api", db: "Db"
) -> None:
    """AC-12 (FR-10, NFR-4): after accepted and denied requests, for every firm balance =
    opening balance + its ledger entries; every ledger transaction sums to zero with one debit
    of minus the total and one credit per payment; the sum of all balances equals the sum of
    all opening balances."""
    # Given a history of requests: one accepted with several payees (one paid twice),
    # one denied for insufficient funds
    accepted = api.post(
        api.body(
            AC12_PAYER,
            [
                api.payment("10.00", AC12_PAYEE_1),
                api.payment("2.50", AC12_PAYEE_2),
                api.payment("0.75", AC12_PAYEE_1),
            ],
        ),
        api.new_key(),
    )
    body = api.assert_result(
        accepted,
        payer=AC12_PAYER,
        payments=[
            (AC12_PAYEE_1, "10.00", "Autotest payment"),
            (AC12_PAYEE_2, "2.50", "Autotest payment"),
            (AC12_PAYEE_1, "0.75", "Autotest payment"),
        ],
        total="13.25",
    )
    denied = api.post(
        api.body(AC12_PAYER, [api.payment("1000000000.00", AC12_PAYEE_2)]), api.new_key()
    )
    api.assert_error(denied, 422, "insufficient_funds")

    # When the reconciliation is run
    unreconciled = db.unreconciled_firms()
    unbalanced = db.unbalanced_bulk_payments()
    balances, openings = db.balance_totals()

    # Then every firm and every ledger transaction reconciles; the total is unchanged
    assert unreconciled == []
    assert unbalanced == []
    assert balances == openings
    # and this request's ledger transaction is one debit and one credit per payment
    ids = [item["id"] for item in body["payments"]]
    assert db.ledger_of(body["bulk_payment_id"]) == [
        (AC12_PAYER, None, -1_325),
        (AC12_PAYEE_1, ids[0], 1_000),
        (AC12_PAYEE_2, ids[1], 250),
        (AC12_PAYEE_1, ids[2], 75),
    ]


def test_ac_13_payment_that_pushes_a_payee_over_the_balance_limit_is_denied(
    api: "Api", db: "Db"
) -> None:
    """AC-13 (NFR-5, FR-9): a payee $1.00 below the limit ($90,000,000,000,000,000.00) would
    receive $1.01 -> 422 ``balance_limit_exceeded``; nothing changes."""
    # Given a payee $1.00 below the balance limit (and a payer with enough funds)
    db.require_balances({AC13_PAYEE_DENY: NEAR_LIMIT_CENTS})
    assert db.balance(AC13_PAYER) >= 101
    before = db.state(AC13_PAYER, AC13_PAYEE_DENY)

    # When a payment would push it one cent over the limit
    response = api.post(api.body(AC13_PAYER, [api.payment("1.01", AC13_PAYEE_DENY)]), api.new_key())

    # Then 422 balance_limit_exceeded, and nothing changed
    api.assert_error(response, 422, "balance_limit_exceeded")
    assert db.state(AC13_PAYER, AC13_PAYEE_DENY) == before
