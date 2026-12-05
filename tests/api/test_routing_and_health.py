"""Responses outside ``POST /v1/bulk-payments``: unknown path, wrong method, ``GET /health``.

docs/architecture.md section 10, API: one case per outcome; status, ``application/json``,
headers and the exact body of api/openapi.yaml.
"""

from typing import TYPE_CHECKING

import pytest

from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.application.ports import UnitOfWork
from firm_payments.interface.routes import build_http_app
from firm_payments.interface.schemas import ErrorResponse, HealthResponse

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

    from tests.api.conftest import ClientFor

pytestmark = pytest.mark.integration


def test_unknown_path_returns_404_with_the_not_found_body(client: "TestClient") -> None:
    """A path the contract does not list -> 404 ``not_found`` with the stable body."""
    response = client.get("/v1/no-such-path")

    assert response.status_code == 404, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "error": {"code": "not_found", "message": "The requested resource was not found."}
    }
    ErrorResponse.model_validate(response.json())


def test_wrong_method_on_bulk_payments_returns_405_listing_the_allowed_method(
    client: "TestClient",
) -> None:
    """``GET /v1/bulk-payments`` -> 405 ``method_not_allowed`` with ``Allow: POST``."""
    response = client.get("/v1/bulk-payments")

    assert response.status_code == 405, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.headers["allow"] == "POST"
    assert response.json() == {
        "error": {
            "code": "method_not_allowed",
            "message": "The method is not allowed for this resource.",
        }
    }
    ErrorResponse.model_validate(response.json())


def test_health_returns_200_ok_when_the_database_is_reachable(client: "TestClient") -> None:
    """The service wired on the real test database -> ``GET /health`` 200 ``ok``."""
    response = client.get("/health")

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"status": "ok"}
    HealthResponse.model_validate(response.json())


def unused_unit_of_work() -> UnitOfWork:
    """``GET /health`` never opens a unit of work; failing loudly proves it."""
    raise AssertionError("GET /health must not open a unit of work")


def test_health_returns_503_service_busy_when_the_database_check_fails(
    client_for: "ClientFor",
) -> None:
    """The database check reports the database unreachable -> 503 ``service_busy``."""
    # Given the app with a database check that fails (boundary fake)
    app = build_http_app(MakeBulkPayment(unused_unit_of_work), lambda: False, lambda: None)

    # When the health check is requested
    with client_for(app) as test_client:
        response = test_client.get("/health")

    # Then the contract's 503 body is returned
    assert response.status_code == 503, response.text
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "error": {"code": "service_busy", "message": "The database is not reachable."}
    }
    ErrorResponse.model_validate(response.json())
