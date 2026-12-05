"""Fixtures shared by the unit tests.

``fake_use_case`` builds ``MakeBulkPayment`` over a fake unit of work: the database port is the
boundary that unit tests may replace. The fake records outcomes, not call order: what was
locked, which balances were set, which transfers were written, which outcome was saved under
which key, and how many commits happened. Tests assert those results.

Test modules cannot import each other (``--import-mode=importlib``), so the recorder type is
imported for annotations only, under ``TYPE_CHECKING``.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import TracebackType
from typing import Self
from uuid import UUID

import pytest

from firm_payments.application.dto import (
    BulkPaymentResult,
    CreatedPayment,
    Outcome,
    StoredOutcome,
)
from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.domain.firm import Firm
from firm_payments.domain.transfer import TransferPlan

FAKE_BULK_PAYMENT_ID = UUID("0b6f3c1e-5d2a-4f8b-9c71-2e4d6a8f1b30")
FAKE_CREATED_AT = datetime(2026, 12, 4, 10, 15, 30, 123456, tzinfo=UTC)
FIRST_FAKE_PAYMENT_ID = 41


@dataclass
class Recorded:
    """What the use case did through the fake ports, across every unit of work it opened."""

    claimed: list[tuple[str, str]] = field(default_factory=list)
    locked: list[frozenset[UUID]] = field(default_factory=list)
    balances_set: list[tuple[tuple[int, int], ...]] = field(default_factory=list)
    transfers: list[tuple[TransferPlan, str]] = field(default_factory=list)
    saved: dict[str, Outcome] = field(default_factory=dict)
    commits: int = 0


def fake_result(plan: TransferPlan) -> BulkPaymentResult:
    """The result the fake transfer port returns for ``plan``: fixed id and time, payment ids
    41, 42, ... in request order."""
    return BulkPaymentResult(
        bulk_payment_id=FAKE_BULK_PAYMENT_ID,
        payer_uuid=plan.payer.uuid,
        total=plan.total,
        payments=tuple(
            CreatedPayment(FIRST_FAKE_PAYMENT_ID + index, o.payee_uuid, o.amount, o.description)
            for index, o in enumerate(plan.orders)
        ),
        created_at=FAKE_CREATED_AT,
    )


class _FakeIdempotency:
    """Keys in ``stored`` already exist (``claim`` returns False, ``get`` returns what they
    hold); every other key is new (``claim`` returns True). ``claim`` records every call; saved
    outcomes go to ``Recorded.saved``."""

    def __init__(self, recorded: Recorded, stored: Mapping[str, StoredOutcome]) -> None:
        self._recorded = recorded
        self._stored = stored

    def claim(self, key: str, request_hash: str) -> bool:
        self._recorded.claimed.append((key, request_hash))
        return key not in self._stored

    def get(self, key: str) -> StoredOutcome:
        if key not in self._stored:
            raise AssertionError(f"get({key!r}) must not be called for a newly claimed key")
        return self._stored[key]

    def save_outcome(self, key: str, outcome: Outcome) -> None:
        self._recorded.saved[key] = outcome


class _FakeFirms:
    """Returns the existing firms among the requested uuids, by ascending id."""

    def __init__(self, recorded: Recorded, firms: tuple[Firm, ...]) -> None:
        self._recorded = recorded
        self._firms = firms

    def lock_by_uuids(self, uuids: frozenset[UUID]) -> Mapping[UUID, Firm]:
        self._recorded.locked.append(uuids)
        return {f.uuid: f for f in sorted(self._firms, key=lambda f: f.id) if f.uuid in uuids}

    def set_balances(self, new_balances: tuple[tuple[int, int], ...]) -> None:
        self._recorded.balances_set.append(new_balances)


class _FakeTransfers:
    """Records the written plan and returns ``fake_result``; raises ``failure`` when given."""

    def __init__(self, recorded: Recorded, failure: Exception | None) -> None:
        self._recorded = recorded
        self._failure = failure

    def add(self, plan: TransferPlan, idempotency_key: str) -> BulkPaymentResult:
        if self._failure is not None:
            raise self._failure
        self._recorded.transfers.append((plan, idempotency_key))
        return fake_result(plan)


class _FakeUnitOfWork:
    """Unit of work over the fake ports; ``commit`` counts in ``Recorded.commits``."""

    def __init__(
        self,
        recorded: Recorded,
        firms: tuple[Firm, ...],
        failure: Exception | None,
        stored: Mapping[str, StoredOutcome],
    ) -> None:
        self._recorded = recorded
        self.firms = _FakeFirms(recorded, firms)
        self.transfers = _FakeTransfers(recorded, failure)
        self.idempotency = _FakeIdempotency(recorded, stored)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None

    def commit(self) -> None:
        self._recorded.commits += 1


FakeUseCase = Callable[..., tuple[MakeBulkPayment, Recorded]]
"""``fake_use_case(*existing_firms, failure=None, stored=None) -> (use case, Recorded)``."""


@pytest.fixture
def fake_use_case() -> FakeUseCase:
    """Factory: ``MakeBulkPayment`` over fake ports where ``existing_firms`` exist.

    ``failure`` (optional) is raised by the transfer port instead of writing. ``stored``
    (optional) maps idempotency keys that already exist to what they hold (replay and conflict).
    """

    def build(
        *existing_firms: Firm,
        failure: Exception | None = None,
        stored: Mapping[str, StoredOutcome] | None = None,
    ) -> tuple[MakeBulkPayment, Recorded]:
        recorded = Recorded()
        keys = {} if stored is None else stored
        use_case = MakeBulkPayment(lambda: _FakeUnitOfWork(recorded, existing_firms, failure, keys))
        return use_case, recorded

    return build
