"""Fixtures for tests against a real TimescaleDB.

Set ``NETSIGHT_TEST_DATABASE_URL`` to a superuser URL (e.g. the compose database or the
CI service). Each test session creates its own database, migrates it, and drops it at
the end; each test starts from empty tables.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator, Iterator
from urllib.parse import urlsplit, urlunsplit

import asyncpg
import pytest

from netsight_backend.db.migrate import upgrade
from netsight_backend.ingest.store import IngestStore
from netsight_backend.settings import DatabaseSettings

ADMIN_URL = os.environ.get("NETSIGHT_TEST_DATABASE_URL")
TABLES = (
    "notifications, alert_anomalies, alerts, anomalies, users, syslog_events, samples, "
    "series, interfaces, devices"
)


def with_database(url: str, name: str) -> str:
    return urlunsplit(urlsplit(url)._replace(path=f"/{name}"))


async def _admin(sql: str) -> None:
    assert ADMIN_URL is not None
    connection = await asyncpg.connect(ADMIN_URL)
    try:
        await connection.execute(sql)
    finally:
        await connection.close()


def create_database() -> str:
    """Create an empty database and return its URL."""
    if not ADMIN_URL:
        pytest.skip("NETSIGHT_TEST_DATABASE_URL not set")
    name = f"netsight_test_{uuid.uuid4().hex[:10]}"
    asyncio.run(_admin(f'CREATE DATABASE "{name}"'))
    return with_database(ADMIN_URL, name)


def drop_database(url: str) -> None:
    name = urlsplit(url).path.lstrip("/")
    asyncio.run(_admin(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    url = create_database()
    try:
        upgrade(DatabaseSettings(database_url=url, db_connect_timeout_s=10))
        yield url
    finally:
        drop_database(url)


@pytest.fixture
async def connection(database_url: str) -> AsyncIterator[asyncpg.Connection]:
    conn = await asyncpg.connect(database_url)
    await conn.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
async def store(database_url: str, connection: asyncpg.Connection) -> AsyncIterator[IngestStore]:
    s = await IngestStore.connect(database_url, pool_size=2)
    try:
        yield s
    finally:
        await s.close()
