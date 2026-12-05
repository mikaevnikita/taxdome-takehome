"""Domain errors.

``InvalidAmount`` is an input error (HTTP 400 at the interface). The other errors are business
denials (HTTP 422); ``plan_transfer`` raises them in a fixed order, first failure wins.
"""

from uuid import UUID

from firm_payments.domain.money import Money


class DomainError(Exception):
    """Base class of every error raised by the domain layer."""


class InvalidAmount(DomainError):
    """An amount string does not match the accepted format or is outside 1..MAX_PAYMENT_CENTS.

    ``text`` is the rejected input as received; ``reason`` is a short, fixed description that is
    safe to show to a client (it never contains internal details).
    """

    def __init__(self, text: str, reason: str) -> None:
        super().__init__(reason)
        self.text = text
        self.reason = reason


class UnknownFirm(DomainError):
    """The payer or at least one payee does not exist.

    ``uuids`` lists every unknown firm uuid, sorted, without duplicates.
    """

    def __init__(self, uuids: tuple[UUID, ...]) -> None:
        super().__init__("unknown firm")
        self.uuids = uuids


class SelfPayment(DomainError):
    """A payment's payee is the payer itself (``firm_uuid``)."""

    def __init__(self, firm_uuid: UUID) -> None:
        super().__init__("self payment")
        self.firm_uuid = firm_uuid


class InsufficientFunds(DomainError):
    """The payer's ``balance`` is lower than the ``total`` of the request."""

    def __init__(self, balance: Money, total: Money) -> None:
        super().__init__("insufficient funds")
        self.balance = balance
        self.total = total


class BalanceLimitExceeded(DomainError):
    """Crediting ``payee_uuid`` would push its balance above ``MAX_BALANCE_CENTS``."""

    def __init__(self, payee_uuid: UUID) -> None:
        super().__init__("balance limit exceeded")
        self.payee_uuid = payee_uuid
