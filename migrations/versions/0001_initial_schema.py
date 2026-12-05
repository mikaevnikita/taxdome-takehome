"""Initial schema: firms, idempotency keys, bulk payments, payments, append-only ledger, grants.

Mirrors docs/architecture.md section 5 exactly. All money columns are BIGINT cents.
Bounds: a balance is 0..9_000_000_000_000_000_000 cents; one payment is 1..100_000_000_000 cents.
Roles ``app`` (service account) and ``autotest_reader`` are created outside the migrations
(scripts/db-init/01-roles.sh); this migration only grants them privileges. ``app`` owns no table:
``SELECT, UPDATE`` on firms, ``SELECT, INSERT, UPDATE`` on idempotency_keys and ``SELECT, INSERT``
only on bulk_payments, payments and ledger_entries. ``autotest_reader`` gets ``SELECT`` only.
Ledger rows are append-only: a trigger rejects UPDATE and DELETE for every role.

Revision ID: 0001
Revises:
Create Date: 2026-12-04
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


UPGRADE_SQL = """
CREATE TABLE firms (
    id                     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name                   TEXT   NOT NULL,
    balance_cents          BIGINT NOT NULL
        CHECK (balance_cents BETWEEN 0 AND 9000000000000000000),
    uuid                   UUID   NOT NULL UNIQUE,
    opening_balance_cents  BIGINT NOT NULL
        CHECK (opening_balance_cents BETWEEN 0 AND 9000000000000000000)
);

CREATE TABLE idempotency_keys (
    key           TEXT        PRIMARY KEY CHECK (key ~ '^[A-Za-z0-9_-]{1,64}$'),
    request_hash  TEXT        NOT NULL,
    outcome       JSONB,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE bulk_payments (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    uuid             UUID        NOT NULL UNIQUE,
    payer_firm_id    BIGINT      NOT NULL REFERENCES firms(id),
    total_cents      BIGINT      NOT NULL CHECK (total_cents > 0),
    idempotency_key  TEXT        NOT NULL UNIQUE REFERENCES idempotency_keys(key),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE payments (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    payer_firm_id    BIGINT      NOT NULL REFERENCES firms(id),
    payee_firm_id    BIGINT      NOT NULL REFERENCES firms(id),
    amount_cents     BIGINT      NOT NULL CHECK (amount_cents BETWEEN 1 AND 100000000000),
    description      TEXT        NOT NULL CHECK (char_length(description) BETWEEN 1 AND 500),
    bulk_payment_id  BIGINT      NOT NULL REFERENCES bulk_payments(id),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (payer_firm_id <> payee_firm_id)
);

CREATE TABLE ledger_entries (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    bulk_payment_id  BIGINT      NOT NULL REFERENCES bulk_payments(id),
    firm_id          BIGINT      NOT NULL REFERENCES firms(id),
    payment_id       BIGINT      REFERENCES payments(id),
    amount_cents     BIGINT      NOT NULL CHECK (amount_cents <> 0),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX payments_bulk_payment_id_idx ON payments (bulk_payment_id);
CREATE INDEX ledger_entries_bulk_payment_id_idx ON ledger_entries (bulk_payment_id);
CREATE INDEX ledger_entries_firm_id_idx ON ledger_entries (firm_id);

CREATE FUNCTION ledger_entries_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'ledger_entries is append-only';
END
$$;

CREATE TRIGGER ledger_entries_no_update_delete
    BEFORE UPDATE OR DELETE ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION ledger_entries_append_only();

GRANT SELECT, UPDATE ON firms TO app;
GRANT SELECT, INSERT, UPDATE ON idempotency_keys TO app;
GRANT SELECT, INSERT ON bulk_payments, payments, ledger_entries TO app;

GRANT SELECT ON firms, idempotency_keys, bulk_payments, payments, ledger_entries
    TO autotest_reader;
"""

DOWNGRADE_SQL = """
DROP TABLE ledger_entries;
DROP FUNCTION ledger_entries_append_only();
DROP TABLE payments;
DROP TABLE bulk_payments;
DROP TABLE idempotency_keys;
DROP TABLE firms;
"""


def upgrade() -> None:
    """Create the tables, constraints, indexes, the append-only trigger and the grants."""
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    """Drop everything created by ``upgrade`` (destroys all data)."""
    op.execute(DOWNGRADE_SQL)
