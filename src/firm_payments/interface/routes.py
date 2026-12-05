"""HTTP routes ``POST /v1/bulk-payments`` and ``GET /health``, and the request log middleware."""

import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC
from typing import Any, Final
from uuid import UUID

import anyio.to_thread
import psycopg
from fastapi import APIRouter, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError

from firm_payments.application.dto import BulkPaymentResult, Denial, MakeBulkPaymentCommand
from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.domain.errors import InvalidAmount
from firm_payments.domain.money import Money, format_amount, parse_amount
from firm_payments.domain.transfer import PaymentOrder
from firm_payments.interface.errors import (
    BODY_FIELD,
    DATABASE_UNREACHABLE_MESSAGE,
    INTERNAL_ERROR_MESSAGE,
    InvalidRequest,
    denial_response,
    error_response,
    install_error_handlers,
    validation_details,
)
from firm_payments.interface.schemas import (
    IDEMPOTENCY_KEY_PATTERN,
    BulkPaymentRequest,
    BulkPaymentResponse,
    ErrorDetail,
    HealthResponse,
    PaymentOut,
)

MAX_BODY_BYTES: Final = 1_048_576

IDEMPOTENCY_KEY_HEADER: Final = "Idempotency-Key"
IDEMPOTENCY_KEY_ISSUE: Final = "required; 1 to 64 characters from A-Z, a-z, 0-9, '_' and '-'"
JSON_CONTENT_TYPE: Final = "application/json"
JSON_CHARSET_PARAMETER: Final = "charset=utf-8"
CONTENT_TYPE_HEADER: Final = "Content-Type"
CONTENT_TYPE_ISSUE: Final = "must be application/json, optionally with charset=utf-8"
BODY_TOO_LARGE_ISSUE: Final = "must be at most 1 MiB"
DUPLICATE_KEY_ISSUE: Final = "duplicate key"
BLANK_DESCRIPTION_ISSUE: Final = "must not be only whitespace"
NUL_DESCRIPTION_ISSUE: Final = "must not contain the NUL character (U+0000)"
"""PostgreSQL ``text`` cannot store NUL, so it is rejected as input instead of failing in the DB."""

THREAD_POOL_TOKENS: Final = 4
"""Threads per instance: on 1 CPU more threads only fight for the GIL and hold row locks longer."""

REQUEST_LOGGER_NAME: Final = "firm_payments.requests"

request_logger = logging.getLogger(REQUEST_LOGGER_NAME)
logger = logging.getLogger(__name__)

router = APIRouter()


def parse_command(
    body: bytes,
    content_type: str | None,
    idempotency_key: str | None,
) -> MakeBulkPaymentCommand:
    """Validate the raw request parts and build the command, or raise ``InvalidRequest``.

    Stages run in order and each stops the request: key, content type, body size (before
    parsing), repeated keys, schema, then amounts and descriptions of every payment.
    """
    if idempotency_key is None or not re.fullmatch(IDEMPOTENCY_KEY_PATTERN, idempotency_key):
        raise InvalidRequest(
            (ErrorDetail(field=IDEMPOTENCY_KEY_HEADER, issue=IDEMPOTENCY_KEY_ISSUE),)
        )
    if not is_json_content_type(content_type):
        raise InvalidRequest((ErrorDetail(field=CONTENT_TYPE_HEADER, issue=CONTENT_TYPE_ISSUE),))
    if len(body) > MAX_BODY_BYTES:
        raise InvalidRequest((ErrorDetail(field=BODY_FIELD, issue=BODY_TOO_LARGE_ISSUE),))
    if has_repeated_key(body):
        raise InvalidRequest((ErrorDetail(field=BODY_FIELD, issue=DUPLICATE_KEY_ISSUE),))
    try:
        request = BulkPaymentRequest.model_validate_json(body)
    except ValidationError as error:
        raise InvalidRequest(validation_details(error)) from None
    details: list[ErrorDetail] = []
    amounts: list[Money] = []
    for index, payment in enumerate(request.payments):
        try:
            amounts.append(parse_amount(payment.amount))
        except InvalidAmount as error:
            details.append(ErrorDetail(field=f"payments[{index}].amount", issue=error.reason))
        if not payment.description.strip():
            details.append(
                ErrorDetail(field=f"payments[{index}].description", issue=BLANK_DESCRIPTION_ISSUE)
            )
        elif "\x00" in payment.description:
            details.append(
                ErrorDetail(field=f"payments[{index}].description", issue=NUL_DESCRIPTION_ISSUE)
            )
    if details:
        raise InvalidRequest(tuple(details))
    return MakeBulkPaymentCommand(
        idempotency_key=idempotency_key,
        payer_uuid=UUID(request.payer_firm_uuid),
        orders=tuple(
            PaymentOrder(
                payee_uuid=UUID(payment.payee_firm_uuid),
                amount=amount,
                description=payment.description,
            )
            for payment, amount in zip(request.payments, amounts, strict=True)
        ),
    )


def has_repeated_key(body: bytes) -> bool:
    """Tell whether a key is repeated within any JSON object of ``body``.

    Rejected instead of last-wins, so a body cannot mean different things to different parsers.
    Keys are compared after unescaping. Unparsable JSON returns ``False`` and is left to
    Pydantic, so its detail stays ``must be valid JSON``.
    """
    repeated = False

    def note_repeats(pairs: list[tuple[str, Any]]) -> None:
        nonlocal repeated
        if len({key for key, _ in pairs}) != len(pairs):
            repeated = True

    try:
        json.loads(body, object_pairs_hook=note_repeats)
    except (ValueError, RecursionError):  # JSONDecodeError and UnicodeDecodeError are ValueError
        return False
    return repeated


def is_json_content_type(content_type: str | None) -> bool:
    """Accept ``application/json`` with no parameter or ``charset=utf-8``, case-insensitively."""
    if content_type is None:
        return False
    media_type, separator, parameters = content_type.partition(";")
    if media_type.strip().lower() != JSON_CONTENT_TYPE:
        return False
    return not separator or parameters.strip().lower() == JSON_CHARSET_PARAMETER


def result_response(result: BulkPaymentResult) -> JSONResponse:
    """Build the 201 response, for a new and a replayed result alike."""
    body = BulkPaymentResponse(
        bulk_payment_id=str(result.bulk_payment_id),
        payer_firm_uuid=str(result.payer_uuid),
        total=format_amount(result.total),
        payments=[
            PaymentOut(
                id=payment.id,
                payee_firm_uuid=str(payment.payee_uuid),
                amount=format_amount(payment.amount),
                description=payment.description,
            )
            for payment in result.payments
        ],
        created_at=result.created_at.astimezone(UTC),
    )
    return JSONResponse(status_code=201, content=body.model_dump(mode="json"))


@router.post("/v1/bulk-payments", status_code=201)
async def post_bulk_payment(request: Request) -> JSONResponse:
    command = parse_command(
        await request.body(),
        request.headers.get("content-type"),
        request.headers.get(IDEMPOTENCY_KEY_HEADER),
    )
    use_case: MakeBulkPayment = request.app.state.make_bulk_payment
    outcome = await run_in_threadpool(use_case.execute, command)
    if isinstance(outcome, Denial):
        return denial_response(outcome)
    request.state.bulk_payment_id = str(outcome.bulk_payment_id)  # for ``log_request``
    return result_response(outcome)


@router.get("/health")
async def get_health(request: Request) -> JSONResponse:
    check_database: Callable[[], bool] = request.app.state.check_database
    if await run_in_threadpool(check_database):
        return JSONResponse(status_code=200, content=HealthResponse(status="ok").model_dump())
    return error_response(503, "service_busy", DATABASE_UNREACHABLE_MESSAGE)


async def log_request(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Log one INFO line per request and answer unhandled exceptions with a fixed 500.

    An unhandled exception is logged once and does not escape, so the server does not log it
    again. A ``DBAPIError`` is logged by type and SQLSTATE only: its driver message can quote the
    failing row.
    """
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except DBAPIError as error:
        sqlstate = error.orig.sqlstate if isinstance(error.orig, psycopg.Error) else None
        logger.error(
            "Database error while handling a request: %s (%s) sqlstate=%s",
            type(error).__name__,
            type(error.orig).__name__,
            sqlstate,
        )
        response = error_response(500, "internal_error", INTERNAL_ERROR_MESSAGE)
    except Exception:
        logger.exception("Unhandled exception while handling a request")
        response = error_response(500, "internal_error", INTERNAL_ERROR_MESSAGE)
    _log_outcome(request, response.status_code, started)
    return response


def _log_outcome(request: Request, status: int, started: float) -> None:
    """Log method, path, status, duration, key and bulk payment id; never a body or header.

    The path is written with ``repr`` so URL text cannot forge fields or lines. A malformed key
    is logged as ``None`` so untrusted text never reaches the log.
    """
    key = request.headers.get(IDEMPOTENCY_KEY_HEADER)
    if key is not None and not re.fullmatch(IDEMPOTENCY_KEY_PATTERN, key):
        key = None
    outcome = {
        "method": request.method,
        # The ASGI path as received; ``request.url.path`` would drop tab, CR and LF.
        "path": str(request.scope["path"]),
        "status": status,
        "duration_ms": (time.perf_counter() - started) * 1000,
        "idempotency_key": key,
        "bulk_payment_id": getattr(request.state, "bulk_payment_id", None),
    }
    request_logger.info(
        "%(method)s %(path)r %(status)d %(duration_ms).1fms "
        "idempotency_key=%(idempotency_key)s bulk_payment_id=%(bulk_payment_id)s",
        outcome,
        extra=outcome,
    )


def build_http_app(
    make_bulk_payment: MakeBulkPayment,
    check_database: Callable[[], bool],
    on_shutdown: Callable[[], None],
) -> FastAPI:
    """Create the app; interactive docs are off, the contract is ``api/openapi.yaml``."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # anyio's default limiter belongs to the running event loop, so it is set here.
        anyio.to_thread.current_default_thread_limiter().total_tokens = THREAD_POOL_TOKENS
        try:
            yield
        finally:
            on_shutdown()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.make_bulk_payment = make_bulk_payment
    app.state.check_database = check_database
    app.include_router(router)
    install_error_handlers(app)
    app.middleware("http")(log_request)
    return app
