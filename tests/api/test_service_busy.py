"""A busy database answers 503 ``service_busy`` with ``Retry-After``.

When the unit of work raises ``ServiceBusy`` (lock timeout, statement timeout, deadlock, pool
exhausted, database unreachable; the translation itself is tested against the real database in
``tests/integration/test_concurrency_and_timeouts.py``), the HTTP answer is exactly the
contract's 503: ``{"error": {"code": "service_busy", "message": "The service is busy. Retry the
request with the same Idempotency-Key."}}``, ``application/json``, ``Retry-After: 1``.

The application is built with ``build_http_app`` around a ``MakeBulkPayment`` whose unit of
work is a test double at the port boundary (as in ``tests/api/test_internal_errors.py``).
"""

from collections.abc import Callable
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self
from uuid import uuid4

import pytest
from fastapi import FastAPI

from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.application.ports import ServiceBusy
from firm_payments.interface.routes import build_http_app
from firm_payments.interface.schemas import ErrorResponse

if TYPE_CHECKING:
    from tests.api.conftest import ClientFor, Post

SERVICE_BUSY_BODY = {
    "error": {
        "code": "service_busy",
        "message": "The service is busy. Retry the request with the same Idempotency-Key.",
    }
}
"""The exact 503 body of ``POST /v1/bulk-payments`` (contract example)."""


class BusyUnitOfWork:
    """Fails like the real unit of work when the database is busy."""

    def __enter__(self) -> Self:
        raise ServiceBusy

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None


def app_with(uow_factory: "Callable[[], Any]") -> FastAPI:
    """The HTTP application around ``MakeBulkPayment(uow_factory)``; the database counts as
    reachable for ``GET /health``."""
    return build_http_app(MakeBulkPayment(uow_factory), lambda: True, lambda: None)


@pytest.mark.timeout(30)
def test_busy_database_gets_503_service_busy_with_retry_after_one_second(
    client_for: "ClientFor", post: "Post"
) -> None:
    """``ServiceBusy`` -> 503, exactly the contract body (no ``details``), ``application/json``
    and ``Retry-After: 1``."""
    # Given a service whose database is busy
    app = app_with(BusyUnitOfWork)

    # When a valid request is sent
    with client_for(app) as client:
        response = post(
            client,
            {
                "payer_firm_uuid": str(uuid4()),
                "payments": [
                    {"amount": "1.00", "payee_firm_uuid": str(uuid4()), "description": "Fee"}
                ],
            },
            str(uuid4()),
        )

    # Then the answer is the contract's retryable 503
    assert response.status_code == 503, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.headers["retry-after"] == "1"
    assert response.json() == SERVICE_BUSY_BODY
    ErrorResponse.model_validate(response.json())
