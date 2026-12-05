"""Data transfer objects of the bulk payment use case. All are frozen.

``Outcome`` is what a processed request produced: an accepted ``BulkPaymentResult`` (HTTP 201)
or a business ``Denial`` (HTTP 422). Both are stored under the payer and the idempotency key and
replayed for a repeat with the same content (``StoredRequest``).
"""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from firm_payments.domain.money import Money
from firm_payments.domain.transfer import PaymentOrder

DenialCode = Literal[
    "unknown_firm",
    "self_payment",
    "insufficient_funds",
    "balance_limit_exceeded",
]
"""Error codes of business denials, as in the API contract."""


@dataclass(frozen=True, slots=True)
class MakeBulkPaymentCommand:
    """A validated bulk payment request.

    ``idempotency_key`` matches ``^[A-Za-z0-9_-]{1,64}$``; ``orders`` has 1..1000 items in
    request order, amounts already parsed into cents.
    """

    idempotency_key: str
    payer_uuid: UUID
    orders: tuple[PaymentOrder, ...]


@dataclass(frozen=True, slots=True)
class CreatedPayment:
    """One stored payment: database ``id``, payee, amount and description."""

    id: int
    payee_uuid: UUID
    amount: Money
    description: str


@dataclass(frozen=True, slots=True)
class BulkPaymentResult:
    """An accepted bulk payment (no request id, no timestamp: the client knows it by its key).

    ``payer_uuid`` is the paying firm, ``total`` the sum of all amounts computed by the server,
    ``payments`` the stored payments in request order.
    """

    payer_uuid: UUID
    total: Money
    payments: tuple[CreatedPayment, ...]


@dataclass(frozen=True, slots=True)
class Denial:
    """A business denial with its contract error ``code`` and a fixed client ``message``."""

    code: DenialCode
    message: str


Outcome = BulkPaymentResult | Denial
"""Result of a processed request; stored under the payer and the idempotency key."""


@dataclass(frozen=True, slots=True)
class StoredRequest:
    """A request remembered under (payer, idempotency key) and the outcome it got.

    ``orders`` is the request's payments in request order (amounts in cents), compared by value
    with a repeat's orders (docs/architecture.md section 3). ``outcome`` is the stored result or
    denial; replaying it reproduces the exact response that was sent.
    """

    orders: tuple[PaymentOrder, ...]
    outcome: Outcome
