"""Ports: what the use case needs from storage, implemented in ``infrastructure``.

All repositories work inside the transaction of the ``UnitOfWork`` that exposes them.
Locking order: the idempotency key is claimed first, then firm rows are locked in one statement
in primary-key order, so payments in opposite directions cannot deadlock.

Implementations raise ``ServiceBusy`` when the database cannot serve the request in time
(lock timeout, statement timeout, deadlock, connection pool exhausted, database unreachable);
the transaction is rolled back and nothing is written.
"""

from collections.abc import Callable, Mapping
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID

from firm_payments.application.dto import BulkPaymentResult, Outcome, StoredOutcome
from firm_payments.domain.firm import Firm
from firm_payments.domain.transfer import TransferPlan


class ServiceBusy(Exception):
    """The database could not serve the request in time; retry with the same idempotency key."""


class IdempotencyRepository(Protocol):
    """Idempotency keys and the outcomes stored under them."""

    def claim(self, key: str, request_hash: str) -> bool:
        """Insert the key with ``request_hash`` and no outcome.

        Returns ``True`` if this transaction now owns the key, ``False`` if the key already
        exists. Waits while another open transaction holds the same key.
        """
        ...

    def get(self, key: str) -> StoredOutcome:
        """Return the stored hash and outcome of an existing ``key``."""
        ...

    def save_outcome(self, key: str, outcome: Outcome) -> None:
        """Store ``outcome`` (result or denial) for a key claimed by this transaction."""
        ...


class FirmRepository(Protocol):
    """Firms and their balances."""

    def lock_by_uuids(self, uuids: frozenset[UUID]) -> Mapping[UUID, Firm]:
        """Resolve and lock the existing firms among ``uuids`` in one statement, by id order.

        Unknown uuids are simply absent from the result.
        """
        ...

    def set_balances(self, new_balances: tuple[tuple[int, int], ...]) -> None:
        """Set ``(firm id, balance in cents)`` pairs for firms locked by this transaction."""
        ...


class TransferRepository(Protocol):
    """Bulk payments, payments and ledger entries."""

    def add(self, plan: TransferPlan, idempotency_key: str) -> BulkPaymentResult:
        """Insert the bulk payment, its payments (request order) and its ledger entries.

        Ledger entries: one debit of the payer (-total, no payment) and one credit per payment
        (+amount, linked to that payment). Returns the stored result.
        """
        ...


class UnitOfWork(Protocol):
    """One database transaction.

    Use as a context manager. ``commit`` makes the work durable; leaving the block without
    ``commit`` (or with an exception) rolls everything back.
    """

    @property
    def firms(self) -> FirmRepository: ...

    @property
    def transfers(self) -> TransferRepository: ...

    @property
    def idempotency(self) -> IdempotencyRepository: ...

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Roll back unless committed; never suppresses an exception."""
        ...

    def commit(self) -> None: ...


UnitOfWorkFactory = Callable[[], UnitOfWork]
"""Creates a new, not yet opened unit of work per request."""
