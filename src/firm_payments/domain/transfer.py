"""Transfer rules: the single place where a bulk payment is accepted or denied."""

from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from firm_payments.domain.errors import (
    BalanceLimitExceeded,
    InsufficientFunds,
    SelfPayment,
    UnknownFirm,
)
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import MAX_BALANCE_CENTS, Money


@dataclass(frozen=True, slots=True)
class PaymentOrder:
    """One requested payment; amount and description are already validated."""

    payee_uuid: UUID
    amount: Money
    description: str


@dataclass(frozen=True, slots=True)
class TransferPlan:
    """An accepted bulk payment; ``orders`` in request order.

    ``new_balances`` holds ``(firm id, cents)`` for the payer and every distinct payee, sorted by
    id. Ledger: one payer debit of -total and one credit per order, summing to zero.
    """

    payer: Firm
    orders: tuple[PaymentOrder, ...]
    total: Money
    new_balances: tuple[tuple[int, int], ...]


def plan_transfer(
    payer_uuid: UUID,
    orders: tuple[PaymentOrder, ...],
    firms_by_uuid: Mapping[UUID, Firm],
) -> TransferPlan:
    """Decide a bulk payment on the locked firm rows in ``firms_by_uuid``.

    First failure wins: ``UnknownFirm``, ``SelfPayment``, ``InsufficientFunds``,
    ``BalanceLimitExceeded``. Several orders to one payee credit it with their sum.
    """
    involved = {payer_uuid} | {order.payee_uuid for order in orders}
    unknown = sorted(uuid for uuid in involved if uuid not in firms_by_uuid)
    if unknown:
        raise UnknownFirm(tuple(unknown))
    if any(order.payee_uuid == payer_uuid for order in orders):
        raise SelfPayment(payer_uuid)
    payer = firms_by_uuid[payer_uuid]
    total = sum(order.amount.cents for order in orders)
    if payer.balance.cents < total:
        raise InsufficientFunds(balance=payer.balance, total=Money(total))
    payee_cents: dict[UUID, int] = {}
    for order in orders:
        current = payee_cents.get(order.payee_uuid, firms_by_uuid[order.payee_uuid].balance.cents)
        payee_cents[order.payee_uuid] = current + order.amount.cents
    new_cents = {payer.id: payer.balance.cents - total}
    # Insertion order: the first offending payee is the first in request order.
    for payee_uuid, cents in payee_cents.items():
        if cents > MAX_BALANCE_CENTS:
            raise BalanceLimitExceeded(payee_uuid)
        new_cents[firms_by_uuid[payee_uuid].id] = cents
    return TransferPlan(
        payer=payer,
        orders=orders,
        total=Money(total),
        new_balances=tuple(sorted(new_cents.items())),
    )
