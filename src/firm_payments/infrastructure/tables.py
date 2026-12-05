"""SQLAlchemy Core table definitions mirroring migration ``0001`` (for building queries only).

The migrations are the source of truth for the schema; these definitions are never used to
create tables. Constraints that only the database enforces (CHECKs, the unique (payer, key) pair)
are documented in migrations/versions/0001_initial_schema.py.
"""

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Identity,
    MetaData,
    SmallInteger,
    Table,
    Text,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

firms = Table(
    "firms",
    metadata,
    Column("id", BigInteger, Identity(always=False), primary_key=True),
    Column("name", Text, nullable=False),
    Column("balance_cents", BigInteger, nullable=False),
    Column("uuid", Uuid(as_uuid=True), nullable=False, unique=True),
)

payments = Table(
    "payments",
    metadata,
    Column("id", BigInteger, Identity(always=False), primary_key=True),
    Column("payer_firm_id", BigInteger, ForeignKey("firms.id"), nullable=False),
    Column("payee_firm_id", BigInteger, ForeignKey("firms.id"), nullable=False),
    Column("amount_cents", BigInteger, nullable=False),
    Column("description", Text, nullable=False),
)

payment_requests = Table(
    "payment_requests",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("payer_firm_id", BigInteger, ForeignKey("firms.id"), nullable=False),
    Column("idempotency_key", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("request", JSONB, nullable=False),
    Column("status_code", SmallInteger, nullable=False),
    Column("response", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
"""``request``: ``{"payments": [{"payee_firm_uuid", "amount_cents", "description"}, ...]}`` in
request order; ``response``: the exact body sent (201 result or 422 error body)."""

payment_request_payments = Table(
    "payment_request_payments",
    metadata,
    Column("payment_id", BigInteger, ForeignKey("payments.id"), primary_key=True),
    Column(
        "payment_request_id",
        BigInteger,
        ForeignKey("payment_requests.id"),
        nullable=False,
    ),
)
