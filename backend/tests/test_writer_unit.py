"""Writer handlers and settings, without a database."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from netsight_backend.db.migrate import main as migrate_main
from netsight_backend.ingest.store import WriteResult, _rowcount
from netsight_backend.settings import DatabaseSettings
from netsight_backend.workers.ingest_writer import IngestWriter
from netsight_common.bus.base import Delivery
from netsight_common.schemas import (
    DeviceInventory,
    MetricBatch,
    Sample,
    SyslogBatch,
    SyslogEvent,
    Topic,
    encode,
)

TS = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


class FakeStore:
    def __init__(self) -> None:
        self.metrics: list[MetricBatch] = []
        self.inventories: list[DeviceInventory] = []
        self.syslog: list[tuple[str, SyslogEvent]] = []

    async def write_metrics(self, batches: Sequence[MetricBatch]) -> WriteResult:
        self.metrics.extend(batches)
        rows = sum(len(b.samples) for b in batches)
        return WriteResult(rows=rows, inserted=rows)

    async def write_inventory(self, inventory: DeviceInventory) -> None:
        self.inventories.append(inventory)

    async def write_syslog(self, agent_events: Sequence[tuple[str, SyslogEvent]]) -> int:
        self.syslog.extend(agent_events)
        return len(agent_events)


def _delivery(topic: str, payload: bytes, n: int = 1) -> Delivery:
    return Delivery(
        id=f"{n}-0", topic=topic, payload=payload, attempt=1, ingested_at_ms=int(TS.timestamp())
    )


def _batch(device: str = "r1") -> MetricBatch:
    return MetricBatch(
        device=device,
        ts=TS,
        source="snmp",
        agent="edge",
        samples=(Sample(metric="cpu_pct", value=12.5),),
    )


async def test_metrics_handler_rejects_invalid_payloads() -> None:
    store = FakeStore()
    writer = IngestWriter(store)  # type: ignore[arg-type]
    good = _delivery(Topic.METRICS, encode(_batch()), 1)
    bad = _delivery(Topic.METRICS, b'{"device": "r1"}', 2)
    garbage = _delivery(Topic.METRICS, b"\xff not json", 3)
    rejected = await writer.handle_metrics([good, bad, garbage])
    assert [r.delivery.id for r in rejected] == ["2-0", "3-0"]
    assert all("invalid MetricBatch" in r.reason for r in rejected)
    assert [b.device for b in store.metrics] == ["r1"]


async def test_inventory_and_syslog_handlers() -> None:
    store = FakeStore()
    writer = IngestWriter(store)  # type: ignore[arg-type]
    inventory = DeviceInventory(device="r1", ts=TS, agent="edge", address="10.0.0.1")
    assert await writer.handle_inventory([_delivery(Topic.INVENTORY, encode(inventory))]) == []
    event = SyslogEvent(
        event_id=uuid.uuid4(), ts=TS, received_at=TS, source_ip="10.0.0.1", message="hello"
    )
    batch = SyslogBatch(agent="edge", events=(event,))
    assert await writer.handle_syslog([_delivery(Topic.SYSLOG, encode(batch))]) == []
    assert store.inventories == [inventory]
    assert store.syslog == [("edge", event)]


def test_database_urls() -> None:
    settings = DatabaseSettings(database_url="postgresql+asyncpg://u:p@db:5432/x")
    assert settings.asyncpg_dsn() == "postgresql://u:p@db:5432/x"
    assert settings.sqlalchemy_url() == "postgresql+asyncpg://u:p@db:5432/x"
    assert "p@db" not in repr(settings)


def test_rowcount() -> None:
    assert _rowcount("INSERT 0 42") == 42


def test_migrate_exits_when_the_database_never_comes_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NETSIGHT_DATABASE_URL", "postgresql://u:p@127.0.0.1:1/x")
    monkeypatch.setenv("NETSIGHT_DB_CONNECT_TIMEOUT_S", "0.5")
    with pytest.raises(SystemExit) as exc:
        migrate_main([])
    assert exc.value.code == 1
