"""``scripts/seed_sample.sql`` loads the sample firms of docs/REQ.md, re-runnably.

The seed runs as the database owner on an empty schema (``clean_database``), exactly as
``make seed`` feeds it to ``psql``: one script with its own ``BEGIN``/``COMMIT``.
Expected rows come from docs/REQ.md -> *Sample request* ($50,000.00, $500.00, $2,000.00) with
``opening_balance_cents = balance_cents``.
"""

from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from sqlalchemy import Connection, Engine, make_url, text

pytestmark = pytest.mark.integration

SEED_FILE = Path(__file__).resolve().parents[2] / "scripts" / "seed_sample.sql"
SAMPLE_FIRMS = [
    (1, "Pinecrest CPA Group", 5_000_000, UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"), 5_000_000),
    (2, "Lopez Bookkeeping", 50_000, UUID("8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"), 50_000),
    (3, "Nair Tax Services", 200_000, UUID("e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"), 200_000),
]


def run_seed(owner_database_url: str) -> None:
    """Execute the seed script as one multi-statement script, like ``psql < seed_sample.sql``."""
    dsn = make_url(owner_database_url).set(drivername="postgresql")
    with psycopg.connect(dsn.render_as_string(hide_password=False), autocommit=True) as conn:
        conn.execute(SEED_FILE.read_bytes())


def all_firms(conn: Connection) -> list[tuple[int, str, int, UUID, int]]:
    """Every firm row ordered by id."""
    rows = conn.execute(
        text("SELECT id, name, balance_cents, uuid, opening_balance_cents FROM firms ORDER BY id")
    ).tuples()
    return [(int(i), str(n), int(b), u, int(o)) for i, n, b, u, o in rows]


@pytest.mark.timeout(60)
def test_seed_creates_the_three_sample_firms_with_their_balances(
    clean_database: None, owner_database_url: str, owner_engine: Engine
) -> None:
    """Pinecrest $50,000.00, Lopez $500.00, Nair $2,000.00; opening = balance."""
    # Given an empty schema, When the seed runs
    run_seed(owner_database_url)

    # Then exactly the three sample firms exist
    with owner_engine.connect() as conn:
        assert all_firms(conn) == SAMPLE_FIRMS


@pytest.mark.timeout(60)
def test_seed_is_re_runnable_and_never_overwrites_existing_firms(
    clean_database: None, owner_database_url: str, owner_engine: Engine
) -> None:
    """A second run inserts nothing and leaves changed balances alone."""
    # Given a seeded database in which Pinecrest's balance moved (with a matching opening
    # balance, so the database stays reconcilable)
    run_seed(owner_database_url)
    with owner_engine.begin() as conn:
        conn.execute(
            text("UPDATE firms SET balance_cents = 123, opening_balance_cents = 123 WHERE id = 1")
        )

    # When the seed runs again
    run_seed(owner_database_url)

    # Then no row was added and the moved balance was kept
    with owner_engine.connect() as conn:
        assert all_firms(conn) == [
            (1, "Pinecrest CPA Group", 123, SAMPLE_FIRMS[0][3], 123),
            *SAMPLE_FIRMS[1:],
        ]


@pytest.mark.timeout(60)
def test_seed_moves_the_identity_past_the_sample_ids(
    clean_database: None, owner_database_url: str, owner_engine: Engine
) -> None:
    """Firms inserted after the seed without an id get id 4, not a collision on 1."""
    run_seed(owner_database_url)
    run_seed(owner_database_url)

    with owner_engine.begin() as conn:
        new_id = conn.execute(
            text(
                "INSERT INTO firms (name, balance_cents, uuid, opening_balance_cents) "
                "VALUES ('After seed', 0, :u, 0) RETURNING id"
            ),
            {"u": uuid4()},
        ).scalar_one()

    assert new_id == 4
