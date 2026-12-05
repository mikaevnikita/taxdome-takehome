"""Central mapping of exceptions and outcomes to HTTP status codes and the stable error body.

Responses never contain tracebacks, exception text, SQL or driver messages. Exceptions not
handled here are answered 500 by the ``log_request`` middleware in ``routes``.

Every error response is built with ``request`` through ``error_response`` or
``denial_response``, which note the error code in ``request.state.error_code`` for the request
log line (``request.state`` is shared by the middleware, the handlers and the routes).
"""

from http import HTTPStatus
from typing import Final

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from firm_payments.application.dto import Denial
from firm_payments.application.make_bulk_payment import IdempotencyConflict
from firm_payments.application.ports import ServiceBusy
from firm_payments.interface.schemas import ErrorBody, ErrorCode, ErrorDetail, ErrorResponse

INVALID_REQUEST_MESSAGE: Final = "The request is invalid."
CONFLICT_MESSAGE: Final = "This Idempotency-Key was already used with a different request."
SERVICE_BUSY_MESSAGE: Final = (
    "The service is busy. Retry the request with the same Idempotency-Key."
)
DATABASE_UNREACHABLE_MESSAGE: Final = "The database is not reachable."
INTERNAL_ERROR_MESSAGE: Final = "Internal server error."
NOT_FOUND_MESSAGE: Final = "The requested resource was not found."
METHOD_NOT_ALLOWED_MESSAGE: Final = "The method is not allowed for this resource."
RETRY_AFTER_SECONDS: Final = 1

BODY_FIELD: Final = "body"
OTHER_ISSUE: Final = "is invalid"
VALIDATION_ISSUES: Final[dict[str, str]] = {
    "json_invalid": "must be valid JSON",
    "model_type": "must be a JSON object",
    "missing": "is required",
    "extra_forbidden": "is not a known field",
    "string_type": "must be a string",
    "string_pattern_mismatch": "must be a hyphenated hexadecimal UUID",
    "string_too_short": "must not be empty",
    "string_too_long": "is longer than allowed",
    "list_type": "must be an array",
    "too_short": "must contain at least one item",
    "too_long": "contains more items than allowed",
}
"""Fixed texts: the input and Pydantic's own messages are never echoed."""


class InvalidRequest(Exception):
    """The request breaks the contract (HTTP 400)."""

    def __init__(self, details: tuple[ErrorDetail, ...]) -> None:
        super().__init__("invalid request")
        self.details = details


def error_response(
    request: Request,
    status_code: int,
    code: ErrorCode,
    message: str,
    *,
    details: tuple[ErrorDetail, ...] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build the stable error body and note ``code`` for the request log line."""
    request.state.error_code = code
    body = ErrorResponse(
        error=ErrorBody(
            code=code,
            message=message,
            details=None if details is None else list(details),
        )
    )
    return JSONResponse(
        status_code=status_code,
        content=body.model_dump(mode="json", exclude_none=True),
        headers=headers,
    )


def denial_response(request: Request, denial: Denial) -> JSONResponse:
    return error_response(request, 422, denial.code, denial.message)


def validation_details(error: ValidationError) -> tuple[ErrorDetail, ...]:
    """Turn Pydantic errors into details with contract paths, in body field order."""
    return tuple(
        ErrorDetail(
            field=field_path(item["loc"]),
            issue=VALIDATION_ISSUES.get(item["type"], OTHER_ISSUE),
        )
        for item in error.errors(include_url=False, include_context=False, include_input=False)
    )


def field_path(location: tuple[int | str, ...]) -> str:
    """``("payments", 2, "amount")`` -> ``payments[2].amount``; the empty location is ``body``."""
    if not location:
        return BODY_FIELD
    path = ""
    for part in location:
        if isinstance(part, int):
            path += f"[{part}]"
        elif path:
            path += f".{part}"
        else:
            path = part
    return path


def install_error_handlers(app: FastAPI) -> None:

    @app.exception_handler(InvalidRequest)
    async def invalid_request(request: Request, exc: InvalidRequest) -> JSONResponse:
        return error_response(
            request, 400, "invalid_request", INVALID_REQUEST_MESSAGE, details=exc.details
        )

    @app.exception_handler(IdempotencyConflict)
    async def idempotency_conflict(request: Request, _exc: IdempotencyConflict) -> JSONResponse:
        return error_response(request, 409, "idempotency_key_conflict", CONFLICT_MESSAGE)

    @app.exception_handler(ServiceBusy)
    async def service_busy(request: Request, _exc: ServiceBusy) -> JSONResponse:
        """Nothing was written and the key was not consumed, so the client may retry with it."""
        return error_response(
            request,
            503,
            "service_busy",
            SERVICE_BUSY_MESSAGE,
            headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
        )

    @app.exception_handler(HTTPException)
    async def routing_error(request: Request, exc: HTTPException) -> JSONResponse:
        """Only routing raises ``HTTPException``; other statuses fail closed as 500."""
        if exc.status_code == HTTPStatus.NOT_FOUND:
            return error_response(request, HTTPStatus.NOT_FOUND, "not_found", NOT_FOUND_MESSAGE)
        if exc.status_code == HTTPStatus.METHOD_NOT_ALLOWED:
            headers = None if exc.headers is None else dict(exc.headers)
            return error_response(
                request,
                HTTPStatus.METHOD_NOT_ALLOWED,
                "method_not_allowed",
                METHOD_NOT_ALLOWED_MESSAGE,
                headers=headers,
            )
        return error_response(request, 500, "internal_error", INTERNAL_ERROR_MESSAGE)
