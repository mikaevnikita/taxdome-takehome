"""``denial_for`` maps each business error to its contract code and fixed message.

docs/architecture.md section 10. The messages
are the 422 bodies of api/openapi.yaml; they never carry the error's data.
"""

from uuid import UUID

import pytest

from firm_payments.application.dto import Denial
from firm_payments.application.make_bulk_payment import denial_for
from firm_payments.domain.errors import (
    BalanceLimitExceeded,
    DomainError,
    InsufficientFunds,
    SelfPayment,
    UnknownFirm,
)
from firm_payments.domain.money import Money

FIRM = UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(
            UnknownFirm((FIRM,)),
            Denial("unknown_firm", "The paying firm or a receiving firm does not exist."),
            id="unknown firm",
        ),
        pytest.param(
            SelfPayment(FIRM), Denial("self_payment", "A firm cannot pay itself."), id="self"
        ),
        pytest.param(
            InsufficientFunds(balance=Money(10_000), total=Money(10_001)),
            Denial(
                "insufficient_funds",
                "The paying firm does not have enough funds for all payments in the request.",
            ),
            id="insufficient funds",
        ),
        pytest.param(
            BalanceLimitExceeded(FIRM),
            Denial(
                "balance_limit_exceeded",
                "A receiving firm's balance would exceed the allowed limit.",
            ),
            id="balance limit",
        ),
    ],
)
def test_denial_for_maps_each_business_error_to_its_code_and_fixed_message(
    error: DomainError, expected: Denial
) -> None:
    """The exact ``Denial`` for each business error."""
    assert denial_for(error) == expected
