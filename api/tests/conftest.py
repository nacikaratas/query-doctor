from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from testcontainers.postgres import PostgresContainer

from query_doctor import demo

# Ryuk (the reaper sidecar) cannot publish its port on some Docker Desktop setups; the fixture below
# stops its own container, so the reaper is optional.
os.environ.setdefault("TESTCONTAINERS_RYUK_DISABLED", "true")

DB_DIR = Path(__file__).resolve().parents[2] / "db"
IMAGE = "query-doctor-pg"
SCALE = 0.1  # 20k customers, 100k orders, 300k order items


@pytest.fixture(scope="session")
def dsn() -> Iterator[str]:
    """PostgreSQL 16 with hypopg + pg_stat_statements, built from ../db/Dockerfile."""
    subprocess.run(["docker", "build", "-q", "-t", IMAGE, str(DB_DIR)], check=True, capture_output=True)
    with PostgresContainer(IMAGE, username="qd", password="qd", dbname="shop") as pg:
        yield pg.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")


@pytest.fixture(scope="session")
def shop(dsn: str) -> str:
    """Seeded demo database whose pg_stat_statements holds the demo workload."""
    with psycopg.connect(dsn) as conn:
        demo.seed(conn, SCALE, log=lambda _: None)
        demo.workload(conn, SCALE, log=lambda _: None)
    return dsn


@pytest.fixture
def admin(shop: str) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    conn = psycopg.connect(shop, autocommit=True)
    yield conn
    conn.close()
