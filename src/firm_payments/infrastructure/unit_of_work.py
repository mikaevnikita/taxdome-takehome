"""One request = one database transaction; leaving the block without ``commit`` rolls back."""

from types import TracebackType
from typing import Self

from sqlalchemy import Connection, Engine, RootTransaction

from firm_payments.infrastructure.repositories import (
    SqlFirmRepository,
    SqlIdempotencyRepository,
    SqlTransferRepository,
    service_busy_on_database_contention,
)


class SqlUnitOfWork:
    """Not reusable: one per request. Repositories exist only inside the ``with`` block."""

    _connection: Connection
    _transaction: RootTransaction
    _firms: SqlFirmRepository
    _transfers: SqlTransferRepository
    _idempotency: SqlIdempotencyRepository

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @property
    def firms(self) -> SqlFirmRepository:
        return self._firms

    @property
    def transfers(self) -> SqlTransferRepository:
        return self._transfers

    @property
    def idempotency(self) -> SqlIdempotencyRepository:
        return self._idempotency

    def __enter__(self) -> Self:
        """Raises ``ServiceBusy`` if no pooled connection is free or the database is down."""
        with service_busy_on_database_contention():
            self._connection = self._engine.connect()
        self._transaction = self._connection.begin()
        self._firms = SqlFirmRepository(self._connection)
        self._transfers = SqlTransferRepository(self._connection, self._firms)
        self._idempotency = SqlIdempotencyRepository(self._connection)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            # Closing the root transaction rolls it back if it was not committed (no-op if it was).
            self._transaction.close()
        finally:
            self._connection.close()

    def commit(self) -> None:
        self._transaction.commit()
