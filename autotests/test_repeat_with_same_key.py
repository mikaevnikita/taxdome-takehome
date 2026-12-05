"""A repeat with the same key and content gets the same 201 and moves no money."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from autotests.conftest import Api, Db

PAYER = "ac140000-0000-4000-8000-000000000001"
PAYEE = "ac140000-0000-4000-8000-000000000002"
START = {PAYER: 100_000, PAYEE: 0}


def test_repeat_with_same_key_and_content_returns_same_201_once(api: "Api", db: "Db") -> None:
    """A request got 201; it is sent again with the same key and the same content, the
    amount written differently (``"300"`` then ``"300.00"``) -> the same 201 and body; money
    moved once. Consecutive requests go through nginx round robin, so the repeat normally lands
    on the other instance. Balances and payments are read through ``AUTOTEST_DB_URL``
    (read-only)."""
    # Given: a request that got 201
    db.require_balances(START)
    key = api.new_key()
    first = api.post(
        {
            "payer_firm_uuid": PAYER,
            "payments": [
                {"amount": "300", "payee_firm_uuid": PAYEE, "description": "Repeated payment"}
            ],
        },
        key,
    )
    first_body = api.assert_result(first, PAYER, [(PAYEE, "300.00", "Repeated payment")], "300.00")

    # When: it is sent again with the same key and content, the amount written as "300.00"
    repeat = api.post(
        {
            "payer_firm_uuid": PAYER,
            "payments": [
                {"amount": "300.00", "payee_firm_uuid": PAYEE, "description": "Repeated payment"}
            ],
        },
        key,
    )

    # Then: the same 201 and body
    assert repeat.status_code == 201, repeat.text
    assert repeat.json() == first_body
    # Then: money moved once
    assert db.payments_of(PAYER) == [
        (first_body["payments"][0]["id"], PAYEE, 30_000, "Repeated payment")
    ]
    assert db.stored_requests(PAYER) == [(key, 201)]
    assert db.balances(PAYER, PAYEE) == {PAYER: 70_000, PAYEE: 30_000}
    db.assert_balance_check(START)
