"""DetectorStore against TimescaleDB (runs when NETSIGHT_TEST_DATABASE_URL is set)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from netsight_backend.detection.store import DetectorStore, NewAnomaly
from netsight_backend.ingest.store import IngestStore
from netsight_common.schemas import MetricBatch, Sample
from netsight_ml.datasets import SeriesKey

END = datetime(2026, 12, 20, tzinfo=UTC)


@pytest.fixture
async def detector_store(
    database_url: str, connection: asyncpg.Connection
) -> AsyncIterator[DetectorStore]:
    s = await DetectorStore.connect(database_url, pool_size=2)
    try:
        yield s
    finally:
        await s.close()


async def _write(store: IngestStore, start: datetime, minutes: int, step_s: int) -> None:
    batches = [
        MetricBatch(
            device="r1",
            ts=start + timedelta(seconds=step_s * i),
            source="sim",
            agent="test",
            samples=(
                Sample(metric="cpu_pct", value=float(i % 7)),
                Sample(metric="if_in_bps", value=1e6 + i, interface="Gi0/1"),
                Sample(metric="snmp_up", value=1.0),
            ),
        )
        for i in range(minutes * 60 // step_s)
    ]
    for chunk in range(0, len(batches), 500):
        await store.write_metrics(batches[chunk : chunk + 500])


async def test_history_mixes_rollups_and_raw_samples(
    store: IngestStore, detector_store: DetectorStore
) -> None:
    await _write(store, END - timedelta(hours=3), minutes=120, step_s=60)  # older: rollups
    await _write(store, END - timedelta(minutes=30), minutes=30, step_s=15)  # recent: raw
    history = await detector_store.history(
        ["cpu_pct", "if_in_bps"], end=END.timestamp(), history_s=3 * 3600, raw_s=3600
    )
    assert set(history) == {SeriesKey("r1", None, "cpu_pct"), SeriesKey("r1", "Gi0/1", "if_in_bps")}
    cpu = history[SeriesKey("r1", None, "cpu_pct")]
    buckets = cpu.t < END.timestamp() - 3600
    assert int(buckets.sum()) == 24  # two hours of 5-minute means, stamped mid-bucket
    assert cpu.t[0] == (END - timedelta(hours=3)).timestamp() + 150
    assert int((~buckets).sum()) == 30 * 4  # the last 30 minutes, raw every 15 s
    assert list(cpu.t) == sorted(cpu.t)


async def test_open_close_and_restart(
    store: IngestStore, detector_store: DetectorStore, connection: asyncpg.Connection
) -> None:
    await _write(store, END - timedelta(minutes=5), minutes=5, step_s=60)
    key = SeriesKey("r1", "Gi0/1", "if_in_bps")
    anomaly = NewAnomaly(
        key=key,
        kind="above_normal",
        severity="warning",
        score=5.6,
        started_at=END,
        detected_at=END + timedelta(seconds=1),
        summary="Tráfico de entrada en Gi0/1 por encima de lo normal",
        details={"model": "iforest"},
    )
    first = await detector_store.open(anomaly)
    assert first is not None
    assert await detector_store.open(anomaly) == first  # redelivered: same row
    unknown = replace(anomaly, key=SeriesKey("nope", None, "cpu_pct"))
    assert await detector_store.open(unknown) is None
    await detector_store.close_anomaly(
        first,
        ended_at=END + timedelta(minutes=2),
        score=6.4,
        severity="critical",
        details={"closed_value": 1.0},
    )
    row = await connection.fetchrow("SELECT * FROM anomalies WHERE id = $1", first)
    assert row["source"] == "detector"
    assert row["interface_id"] is not None
    assert (row["score"], row["severity"]) == (6.4, "critical")
    assert row["ended_at"] == END + timedelta(minutes=2)
    second = await detector_store.open(replace(anomaly, started_at=END + timedelta(minutes=10)))
    assert second is not None
    assert await detector_store.close_stale() == 1
    row = await connection.fetchrow("SELECT ended_at, details FROM anomalies WHERE id = $1", second)
    assert row["ended_at"] is not None
    assert "detector_restart" in row["details"]
