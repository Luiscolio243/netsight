"""Write path and schema against a real TimescaleDB (``-m db``)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest
from alembic import command
from prometheus_client import REGISTRY

from netsight_backend.db.migrate import alembic_config, upgrade
from netsight_backend.ingest.store import IngestStore
from netsight_backend.settings import DatabaseSettings, WriterSettings
from netsight_backend.workers import ingest_writer
from netsight_common.bus import InMemoryBus
from netsight_common.schemas import (
    DeviceInventory,
    InterfaceInfo,
    MetricBatch,
    Sample,
    SyslogBatch,
    SyslogEvent,
    Topic,
    dead_letter_topic,
    encode,
)

from .conftest import create_database, drop_database

pytestmark = pytest.mark.db

T0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def _batch(device: str, ts: datetime, cpu: float = 10.0) -> MetricBatch:
    return MetricBatch(
        device=device,
        ts=ts,
        source="snmp",
        agent="edge-1",
        samples=(
            Sample(metric="cpu_pct", value=cpu),
            Sample(metric="if_in_bps", value=1000.0 + cpu, interface="Gi0/1"),
            Sample(metric="if_in_bps", value=2000.0 + cpu, interface="Gi0/2"),
        ),
    )


async def test_metrics_are_written_once(store: IngestStore, connection: asyncpg.Connection) -> None:
    batches = [_batch("r1", T0), _batch("r2", T0), _batch("r1", T0 + timedelta(seconds=30))]
    first = await store.write_metrics(batches)
    assert (first.rows, first.inserted) == (9, 9)
    again = await store.write_metrics(batches)  # a redelivery must not duplicate rows
    assert (again.rows, again.inserted) == (9, 0)

    assert await connection.fetchval("SELECT count(*) FROM samples") == 9
    assert await connection.fetchval("SELECT count(*) FROM series") == 6
    assert await connection.fetchval("SELECT count(*) FROM interfaces") == 4
    last_seen = await connection.fetchval("SELECT last_seen FROM devices WHERE name = 'r1'")
    assert last_seen == T0 + timedelta(seconds=30)


async def test_a_new_store_reuses_existing_ids(
    store: IngestStore, database_url: str, connection: asyncpg.Connection
) -> None:
    await store.write_metrics([_batch("r1", T0)])
    other = await IngestStore.connect(database_url, pool_size=1)
    try:
        result = await other.write_metrics([_batch("r1", T0 + timedelta(minutes=1))])
    finally:
        await other.close()
    assert result.inserted == 3
    assert await connection.fetchval("SELECT count(*) FROM series") == 3


async def test_inventory_upsert(store: IngestStore, connection: asyncpg.Connection) -> None:
    await store.write_metrics([_batch("r1", T0)])
    inventory = DeviceInventory(
        device="r1",
        ts=T0,
        agent="edge-1",
        address="10.0.0.1",
        sys_name="r1.lab",
        sys_descr="Router",
        interfaces=(
            InterfaceInfo(name="Gi0/1", index=1, description="uplink", speed_bps=10**9),
            InterfaceInfo(name="Gi0/3", index=3, speed_bps=10**8),
        ),
    )
    await store.write_inventory(inventory)
    await store.write_inventory(inventory)
    rows = await connection.fetch(
        "SELECT i.name, i.if_index, i.description, i.speed_bps FROM interfaces i "
        "JOIN devices d ON d.id = i.device_id WHERE d.name = 'r1' ORDER BY i.name"
    )
    assert [tuple(r) for r in rows] == [
        ("Gi0/1", 1, "uplink", 10**9),
        ("Gi0/2", None, None, None),
        ("Gi0/3", 3, None, 10**8),
    ]
    device = await connection.fetchrow("SELECT address, sys_name FROM devices WHERE name = 'r1'")
    assert tuple(device) == ("10.0.0.1", "r1.lab")
    await store.write_metrics([_batch("r1", T0 + timedelta(minutes=1))])
    assert await connection.fetchval("SELECT count(*) FROM interfaces") == 3


async def test_syslog_events(store: IngestStore, connection: asyncpg.Connection) -> None:
    known = SyslogEvent(
        event_id=uuid.uuid4(),
        ts=T0,
        received_at=T0,
        source_ip="10.0.0.1",
        device="r9",
        severity=3,
        app="LINK-3-UPDOWN",
        message="Interface Gi0/1, changed state to down",
    )
    unknown = SyslogEvent(
        event_id=uuid.uuid4(), ts=T0, received_at=T0, source_ip="192.0.2.7", message="who am i"
    )
    assert await store.write_syslog([("edge-1", known), ("edge-1", unknown)]) == 2
    assert await store.write_syslog([("edge-1", known)]) == 0
    rows = await connection.fetch(
        "SELECT d.name, host(e.source_ip), e.severity FROM syslog_events e "
        "LEFT JOIN devices d ON d.id = e.device_id ORDER BY e.source_ip"
    )
    assert [tuple(r) for r in rows] == [("r9", "10.0.0.1", 3), (None, "192.0.2.7", None)]


async def test_rollups_see_fresh_data(store: IngestStore, connection: asyncpg.Connection) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    batches = [_batch("r1", now - timedelta(seconds=10 * i), cpu=float(i)) for i in range(6)]
    await store.write_metrics(batches)
    row = await connection.fetchrow(
        "SELECT sum(n) AS n, min(min) AS lo, max(max) AS hi FROM samples_5m s "
        "JOIN series ON series.id = s.series_id WHERE series.metric = 'cpu_pct'"
    )
    assert (row["n"], row["lo"], row["hi"]) == (6, 0.0, 5.0)


def test_migration_downgrade_and_upgrade_again() -> None:
    url = create_database()
    try:
        settings = DatabaseSettings(database_url=url, db_connect_timeout_s=10)
        upgrade(settings)
        command.downgrade(alembic_config(settings.sqlalchemy_url()), "base")
        upgrade(settings)

        async def tables() -> int:
            conn = await asyncpg.connect(url)
            try:
                return int(
                    await conn.fetchval("SELECT count(*) FROM timescaledb_information.hypertables")
                )
            finally:
                await conn.close()

        assert asyncio.run(tables()) == 2
    finally:
        drop_database(url)


async def test_writer_service_end_to_end(
    database_url: str, connection: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus = InMemoryBus()
    monkeypatch.setattr(ingest_writer, "create_bus", lambda _url: bus)
    settings = WriterSettings(database_url=database_url, bus_url="memory://", batch_size=10)

    def latency_count() -> float:
        value = REGISTRY.get_sample_value(
            "netsight_writer_ingest_latency_seconds_count", {"topic": Topic.METRICS}
        )
        return value or 0.0

    before = latency_count()
    await bus.publish_many(
        Topic.METRICS, [encode(_batch(f"r{i % 3}", T0 + timedelta(seconds=i))) for i in range(25)]
    )
    await bus.publish(Topic.METRICS, b'{"not": "a batch"}')
    await bus.publish(
        Topic.INVENTORY, encode(DeviceInventory(device="r0", ts=T0, agent="edge-1", address="x"))
    )
    event = SyslogEvent(
        event_id=uuid.uuid4(), ts=T0, received_at=T0, source_ip="10.0.0.1", message="m"
    )
    await bus.publish(Topic.SYSLOG, encode(SyslogBatch(agent="edge-1", events=(event,))))

    stop = asyncio.Event()
    task = asyncio.create_task(ingest_writer.run(settings, stop))
    try:
        for _ in range(100):
            if await connection.fetchval("SELECT count(*) FROM samples") == 75:
                break
            await asyncio.sleep(0.05)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=10)

    assert await connection.fetchval("SELECT count(*) FROM samples") == 75
    assert await connection.fetchval("SELECT address FROM devices WHERE name = 'r0'") == "x"
    assert await connection.fetchval("SELECT count(*) FROM syslog_events") == 1
    assert len(bus.messages(dead_letter_topic(Topic.METRICS))) == 1
    assert latency_count() - before == 25


async def test_cache_expiry_follows_deleted_devices(
    database_url: str, connection: asyncpg.Connection
) -> None:
    clock = {"t": 0.0}
    pool = await asyncpg.create_pool(database_url, min_size=1, max_size=1)
    store = IngestStore(pool, cache_ttl_s=60, clock=lambda: clock["t"])
    try:
        await store.write_metrics([_batch("r1", T0)])
        await connection.execute("DELETE FROM samples")
        await connection.execute("DELETE FROM devices")  # cascades to series
        clock["t"] = 61.0
        await store.write_metrics([_batch("r1", T0 + timedelta(minutes=1))])
    finally:
        await pool.close()
    orphans = await connection.fetchval(
        "SELECT count(*) FROM samples s LEFT JOIN series se ON se.id = s.series_id "
        "WHERE se.id IS NULL"
    )
    assert orphans == 0
    assert await connection.fetchval("SELECT count(*) FROM samples") == 3
