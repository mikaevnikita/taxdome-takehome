"""Errors raised by routing have the contract ``Error`` body (AC-15; api/openapi.yaml
``components.responses.NotFound`` / ``MethodNotAllowed``).

- a path not in the contract -> 404 ``not_found``;
- a path of the contract with a method it does not support -> 405 ``method_not_allowed`` and the
  ``Allow`` header listing the supported methods.

Routing does not depend on the database, so the application is ``build_http_app`` with test
doubles at the port boundary; nothing reaches the use case or the database check.
"""

from typing import TYPE_CHECKING, NoReturn

import pytest
from fastapi import FastAPI

from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.interface.routes import build_http_app
from firm_payments.interface.schemas import ErrorResponse

if TYPE_CHECKING:
    from tests.api.conftest import ClientFor

NOT_FOUND_BODY = {
    "error": {"code": "not_found", "message": "The requested resource was not found."}
}
METHOD_NOT_ALLOWED_BODY = {
    "error": {
        "code": "method_not_allowed",
        "message": "The method is not allowed for this resource.",
    }
}


def never_used_unit_of_work() -> NoReturn:
    """Routing errors never open a unit of work."""
    raise AssertionError("a routing error must not run the use case")


def routing_app() -> FastAPI:
    """The HTTP application with doubles: the use case and the database check are never used."""
    return build_http_app(MakeBulkPayment(never_used_unit_of_work), lambda: True, lambda: None)


@pytest.mark.timeout(30)
def test_unknown_path_gets_404_with_the_not_found_error_body(client_for: "ClientFor") -> None:
    """AC-15 / contract ``NotFound``: exactly the ``Error`` body, no ``detail`` key."""
    # Given the service
    with client_for(routing_app()) as client:
        # When a path that is not in the contract is requested
        response = client.post("/v1/no-such-endpoint", json={})

    # Then the contract 404 body is returned
    assert response.status_code == 404, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == NOT_FOUND_BODY
    ErrorResponse.model_validate(response.json())


@pytest.mark.timeout(30)
@pytest.mark.parametrize(
    ("method", "path", "allow"),
    [
        ("GET", "/v1/bulk-payments", "POST"),
        ("DELETE", "/health", "GET"),
    ],
)
def test_unsupported_method_gets_405_with_the_method_not_allowed_body_and_the_allow_header(
    client_for: "ClientFor", method: str, path: str, allow: str
) -> None:
    """AC-15 / contract ``MethodNotAllowed``: exactly the ``Error`` body and the ``Allow``
    header naming the supported method."""
    # Given the service
    with client_for(routing_app()) as client:
        # When a contract path is called with a method it does not support
        response = client.request(method, path)

    # Then the contract 405 body is returned and Allow is kept
    assert response.status_code == 405, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == METHOD_NOT_ALLOWED_BODY
    assert response.headers["allow"] == allow
    ErrorResponse.model_validate(response.json())
