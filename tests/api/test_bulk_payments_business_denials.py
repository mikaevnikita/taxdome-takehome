"""``POST /v1/bulk-payments`` denies business-rule breaches with 422 (AC-7, AC-8, AC-9, AC-13).

The service is built by ``build_app`` on the real test database and driven through
``TestClient``. Each denial answers 422 with exactly the contract ``Error`` body (``unknown_firm``,
``self_payment``, ``balance_limit_exceeded`` or ``insufficient_funds``; fixed message, no
``details``, no ``Retry-After``). Nothing is written and no balance changes; only the denial is
stored under the idempotency key. The full check order is pinned in
``tests/unit/test_transfer_business_denials.py``.
Responses never reveal uuids, balances or amounts.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from firm_payments.domain.firm import Firm
from firm_payments.domain.money import MAX_BALANCE_CENTS

if TYPE_CHECKING:
    from tests.api.conftest import Api

pytestmark = pytest.mark.integration

NEAR_LIMIT_CENTS = MAX_BALANCE_CENTS - 500
"""A payee $5.00 below the balance limit."""
CreateFirms = Callable[..., tuple[Firm, ...]]


# --- AC-7 / AC-9: unknown payer or payee ---------------------------------------------------


@pytest.mark.timeout(60)
def test_unknown_payer_and_unknown_payee_get_422_unknown_firm(
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """AC-7: neither firm exists; no firm row appears."""
    (bystander,) = create_firms(100)
    key = api.new_key()
    before = api.db.table_counts()

    response = api.post(api.body(str(uuid4()), ("1", str(uuid4()), "Ghosts")), key)

    api.assert_denied(response, "unknown_firm", key, before, firms=(bystander,))


# --- AC-8: self-payment --------------------------------------------------------------------


SELF_PAYMENT_CASES = [
    pytest.param(
        [("1.00", "payee", "Valid"), ("1.00", "PAYER", "Upper case")],
        id="payee is the payer written in upper case",
    ),
]
"""Payments as ``(amount, target, description)``: ``payer``, ``PAYER`` (the payer's uuid in
upper case) or ``payee``."""


@pytest.mark.timeout(60)
@pytest.mark.parametrize("payments", SELF_PAYMENT_CASES)
def test_payment_to_the_payer_itself_gets_422_self_payment_and_nothing_changes(
    payments: list[tuple[str, str, str]],
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """AC-8: any payee equal to the payer (in any letter case) -> 422 ``self_payment``; the
    whole request is rejected and nothing changes."""
    # Given a payer with $100.00 and another existing payee
    payer, payee = create_firms(10_000, 0)
    targets = {"payer": str(payer.uuid), "PAYER": str(payer.uuid).upper(), "payee": str(payee.uuid)}
    key = api.new_key()
    before = api.db.table_counts()

    # When one payment of the request goes to the payer itself
    body = api.body(payer, *((amount, targets[who], text_) for amount, who, text_ in payments))
    response = api.post(body, key)

    # Then the whole request is denied as a self-payment
    api.assert_denied(response, "self_payment", key, before, firms=(payer, payee))


# --- AC-13: payee balance limit ------------------------------------------------------------

BALANCE_LIMIT_CASES = [
    pytest.param([("5.01", 1, "One cent over")], id="one cent over the limit"),
]


@pytest.mark.timeout(60)
@pytest.mark.parametrize("payments", BALANCE_LIMIT_CASES)
def test_payee_pushed_over_the_balance_limit_gets_422_and_nothing_changes(
    payments: list[tuple[str, int, str]],
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """AC-13: a payee near the limit would go over -> 422 ``balance_limit_exceeded``."""
    # Given a rich payer, an ordinary payee and a payee $5.00 below the balance limit
    payer, other, near_limit = create_firms(200_000_000_000, 0, NEAR_LIMIT_CENTS)
    payees = (other, near_limit)
    key = api.new_key()
    before = api.db.table_counts()
    body = api.body(payer, *((amount, payees[i], text_) for amount, i, text_ in payments))

    # When the request would push that payee above the limit
    response = api.post(body, key)

    # Then it is denied and nothing changes
    api.assert_denied(
        response, "balance_limit_exceeded", key, before, firms=(payer, other, near_limit)
    )


# --- no leaks ------------------------------------------------------------------------------


@pytest.mark.timeout(60)
def test_denials_never_reveal_uuids_balances_or_amounts(
    create_firms: CreateFirms,
    api: "Api",
) -> None:
    """The 422 message is fixed; no uuid, balance, amount or description leaks."""
    payer, near_limit = create_firms(123_456, NEAR_LIMIT_CENTS)
    ghost = str(uuid4())
    requests = [
        api.body(payer, ("12.34", ghost, "Secret-ish")),
        api.body(payer, ("12.34", payer, "Secret-ish")),
        api.body(payer, ("12.34", near_limit, "Secret-ish")),
    ]
    leaks = (
        ghost,
        ghost.replace("-", ""),
        str(payer.uuid),
        str(near_limit.uuid),
        "123456",
        "1234.56",
        "1234",
        "12.34",
        str(NEAR_LIMIT_CENTS),
        str(MAX_BALANCE_CENTS),
        "Secret-ish",
    )

    for body in requests:
        response = api.post(body, api.new_key())
        assert response.status_code == 422, response.text
        for leaked in leaks:
            assert leaked not in response.text
            assert leaked not in str(response.headers)
