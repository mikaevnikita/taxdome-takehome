"""Request and response models mirroring api/openapi.yaml.

Request models are strict (no type coercion: JSON numbers, booleans and ``null`` are rejected
where a string is expected) and forbid unknown fields. They check structure, types, lengths,
list sizes and the UUID and amount string shapes; checks that need code (amount conversion and
bounds, description not only whitespace) happen when the route builds the command.
All models are frozen.
"""

from datetime import datetime
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

UUID_PATTERN: Final = (
    r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$"
)
IDEMPOTENCY_KEY_PATTERN: Final = r"^[A-Za-z0-9_-]{1,64}$"
AMOUNT_MAX_LENGTH: Final = 13
DESCRIPTION_MAX_LENGTH: Final = 500
PAYMENTS_MAX_ITEMS: Final = 1000

UuidString = Annotated[str, StringConstraints(pattern=UUID_PATTERN)]
"""A hyphenated UUID string in either letter case (contract schema ``Uuid``)."""

AmountIn = Annotated[str, StringConstraints(max_length=AMOUNT_MAX_LENGTH)]
"""Input amount string (contract ``AmountIn``); format and bounds are checked by parse_amount."""

Description = Annotated[str, StringConstraints(min_length=1, max_length=DESCRIPTION_MAX_LENGTH)]
"""1..500 characters (contract ``Description``); "not only whitespace" is checked by the route."""

ErrorCode = Literal[
    "invalid_request",
    "unknown_firm",
    "self_payment",
    "insufficient_funds",
    "balance_limit_exceeded",
    "idempotency_key_conflict",
    "service_busy",
    "internal_error",
    "not_found",
    "method_not_allowed",
]
"""Every error code of the contract's ``Error`` schema."""


class _StrictRequest(BaseModel):
    """Base of request models: strict types, unknown fields rejected, immutable."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class _Response(BaseModel):
    """Base of response models: unknown fields rejected, immutable."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class PaymentIn(_StrictRequest):
    """One payment of a bulk payment request (contract ``PaymentIn``)."""

    amount: AmountIn
    payee_firm_uuid: UuidString
    description: Description


class BulkPaymentRequest(_StrictRequest):
    """Body of ``POST /v1/bulk-payments`` (contract ``BulkPaymentRequest``)."""

    payer_firm_uuid: UuidString
    payments: Annotated[list[PaymentIn], Field(min_length=1, max_length=PAYMENTS_MAX_ITEMS)]


class PaymentOut(_Response):
    """One created payment in a 201 response (contract ``PaymentOut``)."""

    id: int
    payee_firm_uuid: str
    amount: str
    description: str


class BulkPaymentResponse(_Response):
    """Body of a 201 response (contract ``BulkPaymentResult``); payments in request order."""

    bulk_payment_id: str
    payer_firm_uuid: str
    total: str
    payments: list[PaymentOut]
    created_at: datetime


class ErrorDetail(_Response):
    """One offending input of a 400 response, e.g. ``payments[2].amount``."""

    field: str
    issue: str


class ErrorBody(_Response):
    """The ``error`` object of every non-2xx response; ``details`` only for 400."""

    code: ErrorCode
    message: str
    details: list[ErrorDetail] | None = None


class ErrorResponse(_Response):
    """Body of every non-2xx response (contract ``Error``); serialise without ``None`` fields."""

    error: ErrorBody


class HealthResponse(_Response):
    """Body of a 200 ``GET /health`` response (contract ``Health``)."""

    status: Literal["ok"]
