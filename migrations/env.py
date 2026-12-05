"""Alembic environment: runs migrations online as the database owner.

The connection URL is read from ``MIGRATIONS_DATABASE_URL`` with no fallback; a missing value
stops the run with a message naming the variable. The service account (``DATABASE_URL``) is
never used for migrations: it owns no tables and has only the grants given in ``0001``.
Migrations are plain SQL through ``op.execute``; there is no autogenerate target metadata.
"""

import os

from alembic import context
from sqlalchemy import create_engine, pool

URL_VARIABLE = "MIGRATIONS_DATABASE_URL"


def database_url() -> str:
    """Return the owner connection URL or stop with a clear message when it is missing."""
    url = os.environ.get(URL_VARIABLE, "").strip()
    if not url:
        raise SystemExit(f"{URL_VARIABLE} is not set; migrations need the database owner URL.")
    return url


def run_migrations_online() -> None:
    """Apply migrations in one transaction per run on a dedicated, unpooled connection."""
    engine = create_engine(database_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, transaction_per_migration=False)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise SystemExit("Offline (--sql) migrations are not supported; run against a database.")
run_migrations_online()
