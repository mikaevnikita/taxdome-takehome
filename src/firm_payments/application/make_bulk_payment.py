"""Use case: make a bulk payment, all or nothing, exactly once per idempotency key.

One transaction: claim the key (an existing key is a replay or a conflict, no writes) -> lock the
firms -> ``plan_transfer`` -> write balances, payments and ledger -> store the outcome -> commit.
"""

import hashlib
import json
from typing import Final

from firm_payments.application.dto import Denial, DenialCode, MakeBulkPaymentCommand, Outcome
from firm_payments.application.ports import ServiceBusy, UnitOfWorkFactory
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
    """The idempotency key was already used with a different request (HTTP 409)."""


def request_hash(command: MakeBulkPaymentCommand) -> str:
    """SHA-256 of the parsed request without the key; body formatting does not change it."""
    canonical = {
        "payer_uuid": str(command.payer_uuid),
        "payments": [
            {
                "amount_cents": order.amount.cents,
                "payee_uuid": str(order.payee_uuid),
                "description": order.description,
            }
            for order in command.orders
        ],
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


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
        """Return a new or replayed outcome; a replay is not re-decided and writes nothing."""
        key = command.idempotency_key
        fingerprint = request_hash(command)
        with self._uow_factory() as uow:
            if not uow.idempotency.claim(key, fingerprint):
                # Read only: leaving the block without commit writes nothing.
                stored = uow.idempotency.get(key)
                if stored.request_hash != fingerprint:
                    raise IdempotencyConflict
                if stored.outcome is None:
                    raise ServiceBusy
                return stored.outcome
            payee_uuids = {order.payee_uuid for order in command.orders}
            firms = uow.firms.lock_by_uuids(frozenset({command.payer_uuid} | payee_uuids))
            outcome: Outcome
            try:
                plan = plan_transfer(command.payer_uuid, command.orders, firms)
            except (UnknownFirm, SelfPayment, InsufficientFunds, BalanceLimitExceeded) as error:
                # A denial stores only the outcome under the key.
                outcome = denial_for(error)
            else:
                uow.firms.set_balances(plan.new_balances)
                outcome = uow.transfers.add(plan, key)
            uow.idempotency.save_outcome(key, outcome)
            uow.commit()
        return outcome
