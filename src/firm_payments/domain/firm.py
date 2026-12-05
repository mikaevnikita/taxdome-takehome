"""Firm entity: a firm as seen by one bulk payment decision."""

from dataclasses import dataclass
from uuid import UUID

from firm_payments.domain.money import Money


@dataclass(frozen=True, slots=True)
class Firm:
    """A firm with its internal ``id``, public ``uuid`` and current ``balance``.

    Instances are snapshots read under the row lock; a new balance is a new value, never a
    mutation of this object.
    """

    id: int
    uuid: UUID
    balance: Money
