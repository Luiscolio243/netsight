"""Write path into TimescaleDB, on asyncpg.

Every statement is set-based (``unnest`` of arrays) and idempotent (``ON CONFLICT DO
NOTHING`` / upserts), so a batch that is redelivered after a crash is harmless. Device,
interface and series ids are cached in memory; unknown keys are created in bulk.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import asyncpg

from netsight_common.schemas import DeviceInventory, MetricBatch, SyslogEvent

type SeriesKey = tuple[int, int | None, str]

_UPSERT_DEVICES = """
INSERT INTO devices (name, last_seen)
SELECT n, s FROM unnest($1::text[], $2::timestamptz[]) AS x(n, s)
ON CONFLICT (name) DO UPDATE SET last_seen = greatest(devices.last_seen, excluded.last_seen)
RETURNING id, name
"""

_INSERT_INTERFACES = """
INSERT INTO interfaces (device_id, name)
SELECT * FROM unnest($1::int[], $2::text[])
ON CONFLICT ON CONSTRAINT uq_interface_name DO NOTHING
"""
_SELECT_INTERFACES = """
SELECT i.id, i.device_id, i.name
FROM interfaces i JOIN unnest($1::int[], $2::text[]) AS k(d, n)
  ON i.device_id = k.d AND i.name = k.n
"""

_INSERT_SERIES = """
INSERT INTO series (device_id, interface_id, metric)
SELECT * FROM unnest($1::int[], $2::int[], $3::text[])
ON CONFLICT ON CONSTRAINT uq_series_key DO NOTHING
"""
_SELECT_SERIES = """
SELECT s.id, s.device_id, s.interface_id, s.metric
FROM series s JOIN unnest($1::int[], $2::int[], $3::text[]) AS k(d, i, m)
  ON s.device_id = k.d AND s.interface_id IS NOT DISTINCT FROM k.i AND s.metric = k.m
"""

_INSERT_SAMPLES = """
INSERT INTO samples (series_id, ts, value)
SELECT * FROM unnest($1::int[], $2::timestamptz[], $3::float8[])
ON CONFLICT DO NOTHING
"""

_UPSERT_INVENTORY_DEVICE = """
INSERT INTO devices (name, address, sys_name, sys_descr, agent, last_seen)
VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (name) DO UPDATE SET
    address = excluded.address,
    sys_name = excluded.sys_name,
    sys_descr = excluded.sys_descr,
    agent = excluded.agent,
    last_seen = greatest(devices.last_seen, excluded.last_seen)
RETURNING id
"""
_UPSERT_INVENTORY_INTERFACES = """
INSERT INTO interfaces (device_id, name, if_index, description, speed_bps)
SELECT $1, n, i, d, s FROM unnest($2::text[], $3::int[], $4::text[], $5::bigint[]) AS x(n, i, d, s)
ON CONFLICT ON CONSTRAINT uq_interface_name DO UPDATE SET
    if_index = excluded.if_index,
    description = excluded.description,
    speed_bps = excluded.speed_bps
RETURNING id, name
"""

_INSERT_SYSLOG = """
INSERT INTO syslog_events (event_id, ts, received_at, device_id, agent, source_ip,
                           facility, severity, hostname, app, message)
SELECT e, t, r, d, a, ip::inet, f, s, h, ap, m
FROM unnest($1::uuid[], $2::timestamptz[], $3::timestamptz[], $4::int[], $5::text[],
            $6::text[], $7::smallint[], $8::smallint[], $9::text[], $10::text[], $11::text[])
     AS x(e, t, r, d, a, ip, f, s, h, ap, m)
ON CONFLICT DO NOTHING
"""


def _rowcount(status: str) -> int:
    """``INSERT 0 42`` -> 42."""
    return int(status.rsplit(" ", 1)[-1])


@dataclass(frozen=True, slots=True)
class WriteResult:
    rows: int
    """Samples in the batches."""
    inserted: int
    """Samples actually inserted (duplicates from redeliveries are skipped)."""


class IngestStore:
    def __init__(
        self,
        pool: asyncpg.Pool,
        *,
        cache_ttl_s: float = 600.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._pool = pool
        self._devices: dict[str, int] = {}
        self._interfaces: dict[tuple[int, str], int] = {}
        self._series: dict[SeriesKey, int] = {}
        # Ids are cached, so a device deleted from the database would otherwise keep
        # receiving rows under its old ids (samples has no foreign key, by design).
        # Expiring the cache bounds that window.
        self._cache_ttl_s = cache_ttl_s
        self._clock = clock
        self._cache_since = clock()

    def _expire_cache(self) -> None:
        if self._clock() - self._cache_since >= self._cache_ttl_s:
            self._devices.clear()
            self._interfaces.clear()
            self._series.clear()
            self._cache_since = self._clock()

    @classmethod
    async def connect(
        cls, dsn: str, *, pool_size: int = 8, cache_ttl_s: float = 600.0
    ) -> IngestStore:
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=pool_size)
        return cls(pool, cache_ttl_s=cache_ttl_s)

    async def close(self) -> None:
        await self._pool.close()

    # -- id resolution --------------------------------------------------------------------
    async def _device_ids(
        self, connection: Any, last_seen: dict[str, datetime], *, touch: bool
    ) -> dict[str, int]:
        """Ids of the named devices; creates unknown ones. ``touch`` bumps ``last_seen``."""
        names = sorted(last_seen) if touch else sorted(set(last_seen) - set(self._devices))
        if names:
            rows = await connection.fetch(_UPSERT_DEVICES, names, [last_seen[n] for n in names])
            self._devices.update({r["name"]: r["id"] for r in rows})
        return {name: self._devices[name] for name in last_seen}

    async def _interface_ids(self, connection: Any, keys: Iterable[tuple[int, str]]) -> None:
        missing = sorted(set(keys) - set(self._interfaces))
        if not missing:
            return
        devices, names = [k[0] for k in missing], [k[1] for k in missing]
        await connection.execute(_INSERT_INTERFACES, devices, names)
        for row in await connection.fetch(_SELECT_INTERFACES, devices, names):
            self._interfaces[(row["device_id"], row["name"])] = row["id"]

    async def _series_ids(self, connection: Any, keys: Iterable[SeriesKey]) -> None:
        missing = list(set(keys) - set(self._series))
        if not missing:
            return
        columns = ([k[0] for k in missing], [k[1] for k in missing], [k[2] for k in missing])
        await connection.execute(_INSERT_SERIES, *columns)
        for row in await connection.fetch(_SELECT_SERIES, *columns):
            self._series[(row["device_id"], row["interface_id"], row["metric"])] = row["id"]

    # -- writes ---------------------------------------------------------------------------
    async def write_metrics(self, batches: Sequence[MetricBatch]) -> WriteResult:
        if not batches:
            return WriteResult(0, 0)
        self._expire_cache()
        last_seen: dict[str, datetime] = {}
        for batch in batches:
            if batch.device not in last_seen or batch.ts > last_seen[batch.device]:
                last_seen[batch.device] = batch.ts
        async with self._pool.acquire() as connection:
            devices = await self._device_ids(connection, last_seen, touch=True)
            await self._interface_ids(
                connection,
                (
                    (devices[b.device], s.interface)
                    for b in batches
                    for s in b.samples
                    if s.interface is not None
                ),
            )
            keys: list[SeriesKey] = []
            for batch in batches:
                device_id = devices[batch.device]
                for sample in batch.samples:
                    interface_id = (
                        None
                        if sample.interface is None
                        else self._interfaces[(device_id, sample.interface)]
                    )
                    keys.append((device_id, interface_id, sample.metric))
            await self._series_ids(connection, keys)

            series_ids = [self._series[k] for k in keys]
            timestamps = [b.ts for b in batches for _ in b.samples]
            values = [s.value for b in batches for s in b.samples]
            status = await connection.execute(_INSERT_SAMPLES, series_ids, timestamps, values)
        return WriteResult(rows=len(values), inserted=_rowcount(status))

    async def write_inventory(self, inventory: DeviceInventory) -> None:
        interfaces = inventory.interfaces
        async with self._pool.acquire() as connection, connection.transaction():
            device_id = await connection.fetchval(
                _UPSERT_INVENTORY_DEVICE,
                inventory.device,
                inventory.address,
                inventory.sys_name,
                inventory.sys_descr,
                inventory.agent,
                inventory.ts,
            )
            self._devices[inventory.device] = device_id
            rows = await connection.fetch(
                _UPSERT_INVENTORY_INTERFACES,
                device_id,
                [i.name for i in interfaces],
                [i.index for i in interfaces],
                [i.description for i in interfaces],
                [i.speed_bps for i in interfaces],
            )
        for row in rows:
            self._interfaces[(device_id, row["name"])] = row["id"]

    async def write_syslog(self, agent_events: Sequence[tuple[str, SyslogEvent]]) -> int:
        """Store ``(agent, event)`` pairs; returns how many were new."""
        if not agent_events:
            return 0
        self._expire_cache()
        async with self._pool.acquire() as connection:
            named = {e.device: e.received_at for _, e in agent_events if e.device is not None}
            devices = await self._device_ids(connection, named, touch=False) if named else {}
            status = await connection.execute(
                _INSERT_SYSLOG,
                [e.event_id for _, e in agent_events],
                [e.ts for _, e in agent_events],
                [e.received_at for _, e in agent_events],
                [devices.get(e.device) if e.device else None for _, e in agent_events],
                [agent for agent, _ in agent_events],
                [e.source_ip for _, e in agent_events],
                [e.facility for _, e in agent_events],
                [e.severity for _, e in agent_events],
                [e.hostname for _, e in agent_events],
                [e.app for _, e in agent_events],
                [e.message for _, e in agent_events],
            )
        return _rowcount(status)
