"""SQLAlchemy Core table definitions mirroring migration ``0001`` (for building queries only).

The migrations are the source of truth for the schema; these definitions are never used to
create tables. Constraints that only the database enforces (CHECKs, the append-only trigger)
are documented in migrations/versions/0001_initial_schema.py.
"""

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Identity,
    MetaData,
    Table,
    Text,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

firms = Table(
    "firms",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("name", Text, nullable=False),
    Column("balance_cents", BigInteger, nullable=False),
    Column("uuid", Uuid(as_uuid=True), nullable=False, unique=True),
    Column("opening_balance_cents", BigInteger, nullable=False),
)

idempotency_keys = Table(
    "idempotency_keys",
    metadata,
    Column("key", Text, primary_key=True),
    Column("request_hash", Text, nullable=False),
    Column("outcome", JSONB, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

bulk_payments = Table(
    "bulk_payments",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("uuid", Uuid(as_uuid=True), nullable=False, unique=True),
    Column("payer_firm_id", BigInteger, ForeignKey("firms.id"), nullable=False),
    Column("total_cents", BigInteger, nullable=False),
    Column(
        "idempotency_key",
        Text,
        ForeignKey("idempotency_keys.key"),
        nullable=False,
        unique=True,
    ),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

payments = Table(
    "payments",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("payer_firm_id", BigInteger, ForeignKey("firms.id"), nullable=False),
    Column("payee_firm_id", BigInteger, ForeignKey("firms.id"), nullable=False),
    Column("amount_cents", BigInteger, nullable=False),
    Column("description", Text, nullable=False),
    Column("bulk_payment_id", BigInteger, ForeignKey("bulk_payments.id"), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

ledger_entries = Table(
    "ledger_entries",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("bulk_payment_id", BigInteger, ForeignKey("bulk_payments.id"), nullable=False),
    Column("firm_id", BigInteger, ForeignKey("firms.id"), nullable=False),
    Column("payment_id", BigInteger, ForeignKey("payments.id"), nullable=True),
    Column("amount_cents", BigInteger, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
