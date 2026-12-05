"""Ports: what the use case needs from storage, implemented in ``infrastructure``.

All repositories work inside the transaction of the ``UnitOfWork`` that exposes them.
Locking order (docs/architecture.md section 6): the payer and every payee row are locked first, in
one statement in primary-key order, so payments in opposite directions cannot deadlock; the
idempotency key is looked up afterwards, under the payer's lock, so every request with the same
(payer, key) runs after the previous one has committed.

Implementations raise ``ServiceBusy`` when the database cannot serve the request in time
(lock timeout, statement timeout, deadlock, connection pool exhausted, database unreachable);
the transaction is rolled back and nothing is written.
"""

from collections.abc import Callable, Mapping
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID

from firm_payments.application.dto import CreatedPayment, Outcome, StoredRequest
from firm_payments.domain.firm import Firm
from firm_payments.domain.transfer import PaymentOrder, TransferPlan


class ServiceBusy(Exception):
    """The database could not serve the request in time; retry with the same idempotency key."""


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


class PaymentRepository(Protocol):
    """The task's ``payments`` table."""

    def add(self, plan: TransferPlan) -> tuple[CreatedPayment, ...]:
        """Insert one payment per order of ``plan`` (payer -> payee, amount, description).

        Every payee must have been locked through ``FirmRepository.lock_by_uuids`` in this
        transaction. Returns the stored payments with their database ids, in request order.
        """
        ...


class PaymentRequestRepository(Protocol):
    """Requests remembered under (payer firm id, idempotency key), with their outcome."""

    def find(self, payer_firm_id: int, idempotency_key: str) -> StoredRequest | None:
        """Return the request this payer stored under ``idempotency_key``, or ``None``.

        Called with the payer's row locked, so a concurrent request with the same payer and key
        has either committed (and is found) or not started its lookup yet.
        """
        ...

    def add(
        self,
        payer_firm_id: int,
        idempotency_key: str,
        orders: tuple[PaymentOrder, ...],
        outcome: Outcome,
    ) -> None:
        """Store the request (``orders`` in request order) and its ``outcome``.

        A ``BulkPaymentResult`` is stored with status 201 and linked to each of its payments; a
        ``Denial`` with status 422 and no payments. The stored response is the exact body sent
        to the client. Never called for an unknown payer.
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
    def payments(self) -> PaymentRepository: ...

    @property
    def requests(self) -> PaymentRequestRepository: ...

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
