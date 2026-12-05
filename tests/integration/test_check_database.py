"""``check_database`` on a real and an unreachable database (``GET /health``).

``check_database(engine)`` returns ``True`` when a trivial query succeeds and ``False`` when
the database cannot be reached; it never raises for a connectivity error.
"""

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import make_url

from firm_payments.infrastructure.db import check_database

if TYPE_CHECKING:
    from tests.integration.conftest import ServiceEngine

pytestmark = pytest.mark.integration


@pytest.mark.timeout(30)
def test_reachable_database_is_reported_as_reachable(service_engine: "ServiceEngine") -> None:
    """The service engine on the test database -> ``True``."""
    assert check_database(service_engine(1)) is True


@pytest.mark.timeout(30)
def test_unreachable_database_is_reported_as_unreachable_without_raising(
    service_engine: "ServiceEngine", app_database_url: str
) -> None:
    """No database listening at the configured address -> ``False``, no exception."""
    unreachable = (
        make_url(app_database_url)
        .set(host="127.0.0.1", port=1)
        .render_as_string(hide_password=False)
    )

    assert check_database(service_engine(1, unreachable)) is False
