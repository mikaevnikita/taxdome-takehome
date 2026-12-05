"""SQL implementations of the application ports, bound to one open transaction.

Bound parameters only. The claim and the balance update have a fixed shape so SQLAlchemy caches
their compiled form: the claim is ``text`` (the PostgreSQL ``insert`` construct is not
cacheable) and balances go as two arrays to ``unnest`` instead of a variable ``VALUES`` list.
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

import psycopg
from sqlalchemy import BigInteger, Connection, bindparam, column, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from firm_payments.application.dto import (
    BulkPaymentResult,
    CreatedPayment,
    Denial,
    Outcome,
    StoredOutcome,
)
from firm_payments.application.ports import ServiceBusy
from firm_payments.domain.firm import Firm
from firm_payments.domain.money import Money
from firm_payments.domain.transfer import TransferPlan
from firm_payments.infrastructure.tables import (
    bulk_payments,
    firms,
    idempotency_keys,
    ledger_entries,
    payments,
)

BUSY_SQLSTATES: Final = frozenset({"55P03", "57014", "40P01"})
"""Lock timeout, statement timeout, deadlock: "busy, retry"."""

CLAIM_STATEMENT: Final = text(
    "INSERT INTO idempotency_keys (key, request_hash) VALUES (:key, :request_hash)"
    " ON CONFLICT (key) DO NOTHING RETURNING key"
)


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


def _result_to_json(result: BulkPaymentResult) -> dict[str, Any]:
    return {
        "bulk_payment_id": str(result.bulk_payment_id),
        "payer_uuid": str(result.payer_uuid),
        "total_cents": result.total.cents,
        "payments": [
            {
                "id": payment.id,
                "payee_uuid": str(payment.payee_uuid),
                "amount_cents": payment.amount.cents,
                "description": payment.description,
            }
            for payment in result.payments
        ],
        "created_at": result.created_at.isoformat(),
    }


def _result_from_json(data: dict[str, Any]) -> BulkPaymentResult:
    return BulkPaymentResult(
        bulk_payment_id=UUID(data["bulk_payment_id"]),
        payer_uuid=UUID(data["payer_uuid"]),
        total=Money(int(data["total_cents"])),
        payments=tuple(
            CreatedPayment(
                id=int(payment["id"]),
                payee_uuid=UUID(payment["payee_uuid"]),
                amount=Money(int(payment["amount_cents"])),
                description=str(payment["description"]),
            )
            for payment in data["payments"]
        ),
        created_at=datetime.fromisoformat(data["created_at"]),
    )


def _denial_to_json(denial: Denial) -> dict[str, Any]:
    return {"code": denial.code, "message": denial.message}


def _outcome_to_json(outcome: Outcome) -> dict[str, Any]:
    if isinstance(outcome, Denial):
        return _denial_to_json(outcome)
    return _result_to_json(outcome)


def _outcome_from_json(data: dict[str, Any]) -> Outcome:
    """A denial has ``code``, an accepted result never has it."""
    if "code" in data:
        return Denial(code=data["code"], message=str(data["message"]))
    return _result_from_json(data)


class SqlIdempotencyRepository:
    """Outcomes are stored as JSONB with money in integer cents."""

    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def claim(self, key: str, request_hash: str) -> bool:
        with service_busy_on_database_contention():
            return (
                self._connection.execute(
                    CLAIM_STATEMENT, {"key": key, "request_hash": request_hash}
                ).first()
                is not None
            )

    def get(self, key: str) -> StoredOutcome:
        with service_busy_on_database_contention():
            stored_hash, outcome = (
                self._connection.execute(
                    select(idempotency_keys.c.request_hash, idempotency_keys.c.outcome).where(
                        idempotency_keys.c.key == key
                    )
                )
                .tuples()
                .one()
            )
        if outcome is None:
            return StoredOutcome(request_hash=stored_hash, outcome=None)
        return StoredOutcome(request_hash=stored_hash, outcome=_outcome_from_json(outcome))

    def save_outcome(self, key: str, outcome: Outcome) -> None:
        with service_busy_on_database_contention():
            self._connection.execute(
                update(idempotency_keys)
                .where(idempotency_keys.c.key == key)
                .values(outcome=_outcome_to_json(outcome))
            )


class SqlFirmRepository:
    """``locked_ids`` (uuid -> id of every locked firm) spares the transfers a second lookup."""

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


class SqlTransferRepository:
    """Every payee must have been locked through ``firms`` first, else ``add`` raises KeyError."""

    def __init__(self, connection: Connection, firms: SqlFirmRepository) -> None:
        self._connection = connection
        self._firms = firms

    def add(self, plan: TransferPlan, idempotency_key: str) -> BulkPaymentResult:
        with service_busy_on_database_contention():
            # The bulk payment is the ledger transaction, linked to the idempotency key.
            bulk_id, bulk_uuid, created_at = (
                self._connection.execute(
                    insert(bulk_payments)
                    .values(
                        uuid=uuid4(),
                        payer_firm_id=plan.payer.id,
                        total_cents=plan.total.cents,
                        idempotency_key=idempotency_key,
                    )
                    .returning(bulk_payments.c.id, bulk_payments.c.uuid, bulk_payments.c.created_at)
                )
                .tuples()
                .one()
            )
            payment_rows = [
                {
                    "payer_firm_id": plan.payer.id,
                    "payee_firm_id": self._firms.locked_ids[order.payee_uuid],
                    "amount_cents": order.amount.cents,
                    "description": order.description,
                    "bulk_payment_id": bulk_id,
                }
                for order in plan.orders
            ]
            payment_ids = (
                self._connection.execute(
                    insert(payments).returning(payments.c.id, sort_by_parameter_order=True),
                    payment_rows,
                )
                .scalars()
                .all()
            )
            # One debit of -total, one credit per payment: the entries sum to zero.
            debit = {
                "bulk_payment_id": bulk_id,
                "firm_id": plan.payer.id,
                "payment_id": None,
                "amount_cents": -plan.total.cents,
            }
            credits = [
                {
                    "bulk_payment_id": bulk_id,
                    "firm_id": row["payee_firm_id"],
                    "payment_id": payment_id,
                    "amount_cents": row["amount_cents"],
                }
                for row, payment_id in zip(payment_rows, payment_ids, strict=True)
            ]
            self._connection.execute(insert(ledger_entries), [debit, *credits])
        return BulkPaymentResult(
            bulk_payment_id=bulk_uuid,
            payer_uuid=plan.payer.uuid,
            total=plan.total,
            payments=tuple(
                CreatedPayment(
                    id=payment_id,
                    payee_uuid=order.payee_uuid,
                    amount=order.amount,
                    description=order.description,
                )
                for order, payment_id in zip(plan.orders, payment_ids, strict=True)
            ),
            created_at=created_at.astimezone(UTC),
        )
