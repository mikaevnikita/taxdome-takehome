"""Database engine: connection pool and per-connection timeouts.

The lock, statement and idle-in-transaction timeouts keep contention from hanging workers; a
request that hits one is answered 503. ``hide_parameters`` keeps bound values out of error text,
so request data never reaches the logs. Isolation stays at READ COMMITTED.
"""

from typing import Final

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from firm_payments.infrastructure.config import Settings

POOL_TIMEOUT_SECONDS: Final = 2
LOCK_TIMEOUT: Final = "2s"
STATEMENT_TIMEOUT: Final = "5s"
IDLE_IN_TRANSACTION_SESSION_TIMEOUT: Final = "10s"


def create_db_engine(settings: Settings) -> Engine:
    timeouts = (
        f"-c lock_timeout={LOCK_TIMEOUT}"
        f" -c statement_timeout={STATEMENT_TIMEOUT}"
        f" -c idle_in_transaction_session_timeout={IDLE_IN_TRANSACTION_SESSION_TIMEOUT}"
    )
    return create_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=0,
        pool_timeout=POOL_TIMEOUT_SECONDS,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"options": timeouts},
    )


def check_database(engine: Engine) -> bool:
    """``False`` if the database is unreachable or the pool times out; other errors propagate."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except (OperationalError, PoolTimeoutError):
        return False
    return True
