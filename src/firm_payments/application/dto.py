"""Data transfer objects of the bulk payment use case. All are frozen.

``Outcome`` is what a processed request produced: an accepted ``BulkPaymentResult`` (HTTP 201)
or a business ``Denial`` (HTTP 422). Both are stored under the idempotency key and replayed.
"""

from dataclasses import dataclass
from datetime import datetime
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
    """An accepted bulk payment (one ledger transaction).

    ``payments`` are in request order; ``created_at`` is timezone-aware (UTC).
    """

    bulk_payment_id: UUID
    payer_uuid: UUID
    total: Money
    payments: tuple[CreatedPayment, ...]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Denial:
    """A business denial with its contract error ``code`` and a fixed client ``message``."""

    code: DenialCode
    message: str


Outcome = BulkPaymentResult | Denial
"""Result of a processed request; stored under the idempotency key."""


@dataclass(frozen=True, slots=True)
class StoredOutcome:
    """What an idempotency key holds: the hash of the request that claimed it and its outcome.

    ``outcome`` is ``None`` only while the claiming transaction is still open; a committed key
    always has an outcome.
    """

    request_hash: str
    outcome: Outcome | None
