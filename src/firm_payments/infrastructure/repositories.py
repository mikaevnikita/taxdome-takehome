"""SQL implementations of the application ports, bound to one open transaction.

Bound parameters only. The balance update has a fixed shape so SQLAlchemy caches its compiled
form: balances go as two arrays to ``unnest`` instead of a variable ``VALUES`` list.

``payment_requests`` stores JSONB (docs/architecture.md section 5): ``request`` is the normalised
request ``{"payments": [{"payee_firm_uuid", "amount_cents", "description"}, ...]}`` in request
order; ``response`` is the exact response body that was sent, as in ``api/openapi.yaml``: the 201
``BulkPaymentResult`` (``payer_firm_uuid``, ``total``, ``payments`` with ``id``,
``payee_firm_uuid``, ``amount``, ``description``; amounts as strings with two decimals) or the 422
``Error`` body ``{"error": {"code", "message"}}``.
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, Final, cast
from uuid import UUID

import psycopg
from sqlalchemy import BigInteger, Connection, bindparam, column, func, insert, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from firm_payments.application.dto import (
    BulkPaymentResult,
    CreatedPayment,
    Denial,
    DenialCode,
    Outcome,
    StoredRequest,
)
from firm_payments.application.ports import ServiceBusy
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money, format_amount
from firm_payments.domain.transfer import PaymentOrder, TransferPlan
from firm_payments.infrastructure.tables import (
    firms,
    payment_request_payments,
    payment_requests,
    payments,
)

BUSY_SQLSTATES: Final = frozenset({"55P03", "57014", "40P01"})
"""Lock timeout, statement timeout, deadlock: "busy, retry"."""


@contextmanager
def service_busy_on_database_contention() -> Iterator[None]:
    """Raise ``ServiceBusy`` for a pool timeout, a ``BUSY_SQLSTATES`` error or a lost server.

    An ``OperationalError`` without SQLSTATE means the server is unreachable. Other errors,
    constraint violations included, propagate unchanged.
    """
    try:
        yield
    except PoolTimeoutError as error:
        raise ServiceBusy from error
    except OperationalError as error:
        sqlstate = error.orig.sqlstate if isinstance(error.orig, psycopg.Error) else None
        if sqlstate is None or sqlstate in BUSY_SQLSTATES:
            raise ServiceBusy from error
        raise


REQUEST_KIND: Final = "bulk"
"""``payment_requests.kind`` of a bulk payment request (the only kind)."""

ACCEPTED_STATUS: Final = 201
DENIED_STATUS: Final = 422


def request_json(orders: tuple[PaymentOrder, ...]) -> dict[str, Any]:
    """The normalised request stored in ``payment_requests.request``, payments in request order.

    UUIDs as lower-case hyphenated strings, amounts as integer cents.
    """
    return {
        "payments": [
            {
                "payee_firm_uuid": str(order.payee_uuid),
                "amount_cents": order.amount.cents,
                "description": order.description,
            }
            for order in orders
        ]
    }


def orders_from_json(data: dict[str, Any]) -> tuple[PaymentOrder, ...]:
    """Read ``payment_requests.request`` back into orders; inverse of ``request_json``."""
    return tuple(
        PaymentOrder(
            payee_uuid=UUID(item["payee_firm_uuid"]),
            amount=Money(int(item["amount_cents"])),
            description=item["description"],
        )
        for item in data["payments"]
    )


def response_json(outcome: Outcome) -> tuple[int, dict[str, Any]]:
    """The status code (201 or 422) and the exact response body sent for ``outcome``."""
    if isinstance(outcome, Denial):
        return DENIED_STATUS, {"error": {"code": outcome.code, "message": outcome.message}}
    return ACCEPTED_STATUS, {
        "payer_firm_uuid": str(outcome.payer_uuid),
        "total": format_amount(outcome.total),
        "payments": [
            {
                "id": payment.id,
                "payee_firm_uuid": str(payment.payee_uuid),
                "amount": format_amount(payment.amount),
                "description": payment.description,
            }
            for payment in outcome.payments
        ],
    }


def outcome_from_json(status_code: int, body: dict[str, Any]) -> Outcome:
    """Read a stored status and body back into the outcome; inverse of ``response_json``.

    The 201 ``total`` may exceed one payment's maximum, so amounts are read back with integer
    arithmetic here, not with ``parse_amount``.
    """
    if status_code == DENIED_STATUS:
        error = body["error"]
        # The code was written by ``response_json`` from a ``Denial``.
        return Denial(code=cast(DenialCode, error["code"]), message=error["message"])
    return BulkPaymentResult(
        payer_uuid=UUID(body["payer_firm_uuid"]),
        total=_money_from_text(body["total"]),
        payments=tuple(
            CreatedPayment(
                id=int(item["id"]),
                payee_uuid=UUID(item["payee_firm_uuid"]),
                amount=_money_from_text(item["amount"]),
                description=item["description"],
            )
            for item in body["payments"]
        ),
    )


def _money_from_text(text: str) -> Money:
    """``"13251.25"`` (as written by ``format_amount``) -> ``Money(1325125)``."""
    dollars, _, cents = text.partition(".")
    return Money(int(dollars) * 100 + int(cents))


class SqlFirmRepository:
    """``locked_ids`` (uuid -> id of every locked firm) spares the payments a second lookup."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection
        self.locked_ids: dict[UUID, int] = {}

    def lock_by_uuids(self, uuids: frozenset[UUID]) -> Mapping[UUID, Firm]:
        """Lock all rows in one statement ordered by id, so opposite payments cannot deadlock."""
        with service_busy_on_database_contention():
            rows = self._connection.execute(
                select(firms.c.id, firms.c.uuid, firms.c.balance_cents)
                .where(firms.c.uuid.in_(uuids))
                .order_by(firms.c.id)
                .with_for_update()
            ).tuples()
            locked = {
                firm_uuid: Firm(id=firm_id, uuid=firm_uuid, balance=Money(cents))
                for firm_id, firm_uuid, cents in rows
            }
        self.locked_ids.update((firm_uuid, firm.id) for firm_uuid, firm in locked.items())
        return locked

    def set_balances(self, new_balances: tuple[tuple[int, int], ...]) -> None:
        new = (
            func.unnest(
                bindparam("ids", type_=ARRAY(BigInteger)),
                bindparam("cents", type_=ARRAY(BigInteger)),
            )
            .table_valued(column("id", BigInteger), column("cents", BigInteger))
            .render_derived(name="new_balances")
        )
        parameters = {
            "ids": [firm_id for firm_id, _ in new_balances],
            "cents": [cents for _, cents in new_balances],
        }
        with service_busy_on_database_contention():
            self._connection.execute(
                update(firms).where(firms.c.id == new.c.id).values(balance_cents=new.c.cents),
                parameters,
            )


class SqlPaymentRepository:
    """Every payee must have been locked through ``firms`` first, else ``add`` raises KeyError."""

    def __init__(self, connection: Connection, firms: SqlFirmRepository) -> None:
        self._connection = connection
        self._firms = firms

    def add(self, plan: TransferPlan) -> tuple[CreatedPayment, ...]:
        """Insert one ``payments`` row per order in one statement; ids returned in request order."""
        rows = [
            {
                "payer_firm_id": plan.payer.id,
                "payee_firm_id": self._firms.locked_ids[order.payee_uuid],
                "amount_cents": order.amount.cents,
                "description": order.description,
            }
            for order in plan.orders
        ]
        with service_busy_on_database_contention():
            ids = (
                self._connection.execute(
                    insert(payments).returning(payments.c.id, sort_by_parameter_order=True),
                    rows,
                )
                .scalars()
                .all()
            )
        return tuple(
            CreatedPayment(
                id=int(payment_id),
                payee_uuid=order.payee_uuid,
                amount=order.amount,
                description=order.description,
            )
            for payment_id, order in zip(ids, plan.orders, strict=True)
        )


class SqlPaymentRequestRepository:
    """``payment_requests`` and ``payment_request_payments``; rows are only inserted."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def find(self, payer_firm_id: int, idempotency_key: str) -> StoredRequest | None:
        """Select ``request``, ``status_code``, ``response`` by (payer firm id, key)."""
        with service_busy_on_database_contention():
            row = (
                self._connection.execute(
                    select(
                        payment_requests.c.request,
                        payment_requests.c.status_code,
                        payment_requests.c.response,
                    ).where(
                        payment_requests.c.payer_firm_id == payer_firm_id,
                        payment_requests.c.idempotency_key == idempotency_key,
                    )
                )
                .tuples()
                .one_or_none()
            )
        if row is None:
            return None
        request, status_code, response = row
        return StoredRequest(
            orders=orders_from_json(request),
            outcome=outcome_from_json(int(status_code), response),
        )

    def add(
        self,
        payer_firm_id: int,
        idempotency_key: str,
        orders: tuple[PaymentOrder, ...],
        outcome: Outcome,
    ) -> None:
        """Insert the request row (kind ``bulk``) and, for a 201, one link row per payment."""
        status_code, response = response_json(outcome)
        with service_busy_on_database_contention():
            request_id = self._connection.execute(
                insert(payment_requests)
                .values(
                    payer_firm_id=payer_firm_id,
                    idempotency_key=idempotency_key,
                    kind=REQUEST_KIND,
                    request=request_json(orders),
                    status_code=status_code,
                    response=response,
                )
                .returning(payment_requests.c.id)
            ).scalar_one()
            if isinstance(outcome, BulkPaymentResult):
                self._connection.execute(
                    insert(payment_request_payments),
                    [
                        {"payment_id": payment.id, "payment_request_id": request_id}
                        for payment in outcome.payments
                    ],
                )
