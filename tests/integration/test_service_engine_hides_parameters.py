"""Database errors raised through the service engine carry no SQL parameters.

The engine built by ``create_db_engine`` hides bound parameters (``hide_parameters=True``, so
request data never reaches logs), so the text of a SQLAlchemy error raised by a failing
statement -- what a traceback would print -- never contains the values the statement was given.
The statement here fails for a reason unrelated to the value (division by zero), so the
database's own message cannot contain it either; only SQLAlchemy's parameter rendering could.
"""

from typing import TYPE_CHECKING

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

if TYPE_CHECKING:
    from tests.integration.conftest import ServiceEngine

pytestmark = pytest.mark.integration

PARAMETER_SENTINEL = "Zq9ParameterSentinel"
DIVISION_BY_ZERO_SQLSTATE = "22012"


@pytest.mark.timeout(30)
def test_error_of_a_failing_statement_does_not_show_its_bound_parameters(
    service_engine: "ServiceEngine",
) -> None:
    """A statement given a sentinel value fails on the real database; the raised error's text
    (and its ``repr``) does not contain the value."""
    # Given the service engine and a statement that fails whatever its parameter is
    engine = service_engine(1)

    # When it runs with a sentinel parameter
    with pytest.raises(DBAPIError) as caught, engine.connect() as conn:
        conn.execute(
            text("SELECT CAST(:value AS text), 1 / (SELECT count(*) FROM firms WHERE false)"),
            {"value": PARAMETER_SENTINEL},
        )

    # Then it is the expected database error, and its text shows no parameter value
    assert isinstance(caught.value.orig, psycopg.Error)
    assert caught.value.orig.sqlstate == DIVISION_BY_ZERO_SQLSTATE
    assert PARAMETER_SENTINEL not in str(caught.value)
    assert PARAMETER_SENTINEL not in repr(caught.value)
