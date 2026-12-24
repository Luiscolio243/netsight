"""Database access of the online detector (asyncpg).

* **History** for baselines and feature windows: per series, 5-minute means from
  ``samples_5m`` for the older part of the window and raw samples for the most recent day
  (the baseline scale is measured on raw residuals). One query per series keeps memory
  bounded; values come back as arrays.
* **Anomalies**: rows with ``source = 'detector'``, opened and closed as the detector
  decides. Rows left open by a previous run are closed at start-up.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import asyncpg
import numpy as np

from netsight_ml.datasets import SeriesKey

SOURCE = "detector"
BUCKET_S = 300.0

_SERIES = """
SELECT s.id, d.name AS device, i.name AS interface, s.metric
FROM series s
JOIN devices d ON d.id = s.device_id
LEFT JOIN interfaces i ON i.id = s.interface_id
WHERE s.metric = ANY($1::text[])
ORDER BY s.id
"""
_ROLLUP = """
SELECT coalesce(array_agg(extract(epoch FROM bucket)::float8 ORDER BY bucket), '{}'),
       coalesce(array_agg(avg ORDER BY bucket), '{}')
FROM samples_5m WHERE series_id = $1 AND bucket >= $2 AND bucket < $3
"""
_RAW = """
SELECT coalesce(array_agg(extract(epoch FROM ts)::float8 ORDER BY ts), '{}'),
       coalesce(array_agg(value ORDER BY ts), '{}')
FROM samples WHERE series_id = $1 AND ts >= $2 AND ts < $3
"""
_IDS = """
SELECT d.id AS device_id, i.id AS interface_id
FROM devices d LEFT JOIN interfaces i ON i.device_id = d.id AND i.name = $2
WHERE d.name = $1
"""
_OPEN = """
INSERT INTO anomalies (device_id, interface_id, metric, kind, source, external_id, severity,
                       score, started_at, detected_at, summary, details)
VALUES ($1, $2, $3, $4, 'detector', $5, $6, $7, $8, $9, $10, $11::jsonb)
ON CONFLICT ON CONSTRAINT uq_anomaly_source_ref DO UPDATE SET score = excluded.score
RETURNING id
"""
_CLOSE = """
UPDATE anomalies
SET ended_at = greatest(started_at, $2), score = greatest(score, $3), severity = $4,
    details = details || $5::jsonb
WHERE id = $1
"""
_CLOSE_STALE = """
UPDATE anomalies
SET ended_at = greatest(started_at, now()),
    details = details || '{"closed_by": "detector_restart"}'::jsonb
WHERE source = 'detector' AND ended_at IS NULL
"""


@dataclass(frozen=True, slots=True)
class History:
    t: np.ndarray
    x: np.ndarray

    @property
    def size(self) -> int:
        return int(self.t.shape[0])


@dataclass(frozen=True, slots=True)
class NewAnomaly:
    key: SeriesKey
    kind: str
    severity: str
    score: float
    started_at: datetime
    detected_at: datetime
    summary: str
    details: dict[str, Any]

    @property
    def external_id(self) -> str:
        return f"{self.key.label()}@{int(self.started_at.timestamp() * 1000)}"


def _utc(epoch_s: float) -> datetime:
    return datetime.fromtimestamp(epoch_s, tz=UTC)


class DetectorStore:
    def __init__(self, pool: asyncpg.Pool, *, concurrency: int = 4) -> None:
        self._pool = pool
        self._concurrency = concurrency
        self._ids: dict[tuple[str, str | None], tuple[int, int | None]] = {}

    @classmethod
    async def connect(cls, dsn: str, *, pool_size: int = 4) -> DetectorStore:
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=pool_size)
        return cls(pool, concurrency=pool_size)

    async def close(self) -> None:
        await self._pool.close()

    async def history(
        self, metrics: list[str], *, end: float, history_s: float, raw_s: float
    ) -> dict[SeriesKey, History]:
        """Samples of every series of ``metrics`` in ``[end - history_s, end)``."""
        start, split = end - history_s, end - raw_s
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(_SERIES, metrics)
        gate = asyncio.Semaphore(self._concurrency)

        async def one(row: Any) -> tuple[SeriesKey, History]:
            async with gate, self._pool.acquire() as connection:
                rollup = await connection.fetchrow(_ROLLUP, row["id"], _utc(start), _utc(split))
                raw = await connection.fetchrow(_RAW, row["id"], _utc(split), _utc(end))
            bt, bx = (rollup[0], rollup[1]) if rollup else ([], [])
            rt, rx = (raw[0], raw[1]) if raw else ([], [])
            key = SeriesKey(row["device"], row["interface"], row["metric"])
            t = np.concatenate([np.asarray(bt, dtype=np.float64) + BUCKET_S / 2, rt])
            x = np.concatenate([np.asarray(bx, dtype=np.float64), rx])
            return key, History(t.astype(np.float64), x.astype(np.float64))

        pairs = await asyncio.gather(*(one(row) for row in rows))
        return {key: h for key, h in pairs if h.size}

    async def _resolve(self, connection: Any, key: SeriesKey) -> tuple[int, int | None] | None:
        cache_key = (key.device, key.interface)
        if cache_key not in self._ids:
            row = await connection.fetchrow(_IDS, key.device, key.interface)
            if row is None:
                return None
            self._ids[cache_key] = (row["device_id"], row["interface_id"])
        return self._ids[cache_key]

    async def open(self, anomaly: NewAnomaly) -> int | None:
        """Insert the anomaly; ``None`` if its device is not in the database yet."""
        async with self._pool.acquire() as connection:
            ids = await self._resolve(connection, anomaly.key)
            if ids is None:
                return None
            anomaly_id: int = await connection.fetchval(
                _OPEN,
                ids[0],
                ids[1],
                anomaly.key.metric,
                anomaly.kind,
                anomaly.external_id,
                anomaly.severity,
                anomaly.score,
                anomaly.started_at,
                anomaly.detected_at,
                anomaly.summary,
                json.dumps(anomaly.details),
            )
            return anomaly_id

    async def close_anomaly(
        self,
        anomaly_id: int,
        *,
        ended_at: datetime,
        score: float,
        severity: str,
        details: dict[str, Any],
    ) -> None:
        async with self._pool.acquire() as connection:
            await connection.execute(
                _CLOSE, anomaly_id, ended_at, score, severity, json.dumps(details)
            )

    async def close_stale(self) -> int:
        async with self._pool.acquire() as connection:
            status: str = await connection.execute(_CLOSE_STALE)
        return int(status.rsplit(" ", 1)[-1])
