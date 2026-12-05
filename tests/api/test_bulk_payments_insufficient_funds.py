"""``POST /v1/bulk-payments`` denies an unaffordable request with 422 (AC-2, AC-9).

The service is built by ``build_app`` on the real test database and driven through
``TestClient``. A payer whose balance is below the server-computed total gets 422 with exactly
the contract ``Error`` body (``insufficient_funds``, fixed message, no ``details``, no
``Retry-After``). Nothing is written and no balance changes; the denial is stored under the
idempotency key.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest

from firm_payments.domain.firm import Firm

if TYPE_CHECKING:
    from tests.api.conftest import Api

pytestmark = pytest.mark.integration

CreateFirms = Callable[..., tuple[Firm, ...]]


# --- AC-2: insufficient funds -> 422, nothing written --------------------------------------

AC2_CASES = [
    pytest.param(
        199_999_999_999,
        [("1000000000", 0, "Largest"), ("1000000000.00", 1, "Largest again")],
        id="two largest payments, one cent short",
    ),
]


@pytest.mark.timeout(60)
@pytest.mark.parametrize(("payer_cents", "payments"), AC2_CASES)
def test_payer_without_enough_funds_gets_422_and_nothing_changes(
    payer_cents: int,
    payments: list[tuple[str, int, str]],
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """AC-2 / AC-9: 422 ``insufficient_funds`` with exactly the contract body; no payment, bulk
    payment, ledger entry or balance change; the denial is stored under the key."""
    # Given a payer whose balance is below the total of the request
    payer, first, second = create_firms(payer_cents, 0, 250)
    payees = (first, second)
    body = api.body(payer, *((amount, payees[i], text_) for amount, i, text_ in payments))
    key = api.new_key()
    before = api.db.table_counts()

    # When it sends the request
    response = api.post(body, key)

    # Then the whole request is denied, nothing changes and the denial is stored under the key
    api.assert_denied(response, "insufficient_funds", key, before, firms=(payer, first, second))


@pytest.mark.timeout(60)
def test_422_body_does_not_reveal_the_balance_or_the_total(
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """The denial message is fixed; no amounts, uuids or internals are echoed."""
    payer, payee = create_firms(123_456, 0)

    response = api.post(api.body(payer, ("1234.57", payee, "Secret-ish")), api.new_key())

    assert response.status_code == 422, response.text
    for leaked in ("1234.56", "123456", "1234.57", "123457", str(payer.uuid), "Secret-ish"):
        assert leaked not in response.text


@pytest.mark.timeout(60)
def test_after_a_denial_the_payer_can_still_pay_exactly_its_balance(
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """AC-2 then AC-3: the denial left the payer intact; $100.00 then pays exactly $100.00."""
    # Given a payer with $100.00 whose request of $100.01 was denied
    payer, first, second = create_firms(10_000, 0, 250)
    denied = api.post(
        api.body(payer, ("50", first, "Half"), ("50.01", second, "Half and a cent")),
        api.new_key(),
    )
    assert denied.status_code == 422, denied.text

    # When it sends an affordable request with a new key
    accepted = api.post(
        api.body(payer, ("50", first, "Half"), ("50", second, "Other half")),
        api.new_key(),
    )

    # Then it is accepted and the balances move only once, by the accepted request
    assert accepted.status_code == 201, accepted.text
    assert accepted.json()["total"] == "100.00"
    assert api.db.balances(payer, first, second) == [0, 5_000, 5_250]
