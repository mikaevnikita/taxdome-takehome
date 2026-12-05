"""Use case: make a bulk payment, all or nothing, exactly once per payer and idempotency key.

One transaction: lock the firms -> look up the key under the payer's lock (a stored request is a
replay or a conflict, no writes) -> ``plan_transfer`` -> write balances and payments -> store the
request with its outcome -> commit.
"""

from typing import Final

from firm_payments.application.dto import (
    BulkPaymentResult,
    Denial,
    DenialCode,
    MakeBulkPaymentCommand,
    Outcome,
)
from firm_payments.application.ports import UnitOfWorkFactory
from firm_payments.domain.errors import (
    BalanceLimitExceeded,
    DomainError,
    InsufficientFunds,
    SelfPayment,
    UnknownFirm,
)
from firm_payments.domain.transfer import plan_transfer

DENIAL_MESSAGES: Final[dict[DenialCode, str]] = {
    "unknown_firm": "The paying firm or a receiving firm does not exist.",
    "self_payment": "A firm cannot pay itself.",
    "insufficient_funds": (
        "The paying firm does not have enough funds for all payments in the request."
    ),
    "balance_limit_exceeded": "A receiving firm's balance would exceed the allowed limit.",
}


class IdempotencyConflict(Exception):
    """The payer already used the idempotency key for a request with other content (HTTP 409)."""


def denial_for(error: DomainError) -> Denial:
    """Map a business denial to its ``Denial``; ``TypeError`` for any other domain error."""
    code: DenialCode
    if isinstance(error, UnknownFirm):
        code = "unknown_firm"
    elif isinstance(error, SelfPayment):
        code = "self_payment"
    elif isinstance(error, InsufficientFunds):
        code = "insufficient_funds"
    elif isinstance(error, BalanceLimitExceeded):
        code = "balance_limit_exceeded"
    else:
        raise TypeError(f"not a business denial: {type(error).__name__}")
    return Denial(code=code, message=DENIAL_MESSAGES[code])


class MakeBulkPayment:
    """Executes bulk payments; one call is one database transaction."""

    def __init__(self, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    def execute(self, command: MakeBulkPaymentCommand) -> Outcome:
        """Return a new or replayed outcome in one unit of work (docs/architecture.md section 6).

        1. Lock the payer and every payee in one statement (``uow.firms.lock_by_uuids``).
        2. Unknown payer: return ``Denial(unknown_firm)``; nothing is stored (no payer to store
           it for), so the key is not consumed.
        3. Look up ``(payer id, idempotency_key)`` under the payer's lock
           (``uow.requests.find``). Found with ``orders`` equal to ``command.orders`` (value
           equality, request order): return the stored outcome, not re-decided, even if balances
           changed since; nothing is written. Found with different orders: raise
           ``IdempotencyConflict``; nothing is written.
        4. Decide with ``plan_transfer`` on the locked firms; a business error becomes a
           ``Denial`` via ``denial_for``.
        5. Write: accepted -> ``uow.firms.set_balances``, ``uow.payments.add`` and
           ``uow.requests.add`` with the ``BulkPaymentResult`` (status 201); denied ->
           ``uow.requests.add`` with the ``Denial`` (status 422) only.
        6. Commit, then return the outcome.

        ``ServiceBusy`` from a repository propagates; the transaction is rolled back and nothing
        is stored.
        """
        payee_uuids = {order.payee_uuid for order in command.orders}
        with self._uow_factory() as uow:
            firms = uow.firms.lock_by_uuids(frozenset({command.payer_uuid} | payee_uuids))
            payer = firms.get(command.payer_uuid)
            if payer is None:
                # Leaving the block without commit writes nothing.
                return denial_for(UnknownFirm((command.payer_uuid,)))
            stored = uow.requests.find(payer.id, command.idempotency_key)
            if stored is not None:
                if stored.orders != command.orders:
                    raise IdempotencyConflict
                return stored.outcome
            outcome: Outcome
            try:
                plan = plan_transfer(command.payer_uuid, command.orders, firms)
            except (UnknownFirm, SelfPayment, InsufficientFunds, BalanceLimitExceeded) as error:
                outcome = denial_for(error)
            else:
                uow.firms.set_balances(plan.new_balances)
                outcome = BulkPaymentResult(
                    payer_uuid=command.payer_uuid,
                    total=plan.total,
                    payments=uow.payments.add(plan),
                )
            uow.requests.add(payer.id, command.idempotency_key, command.orders, outcome)
            uow.commit()
        return outcome
