"""Read queries for devices and time series.

Time-series reads use SQL text (Timescale continuous aggregates, ``LATERAL`` lookups);
the entity listings in the routes use SQLAlchemy Core expressions.

"Latest value" lookups are bounded to a recent window (``lookback``) so they only touch
the newest chunks; each one is an index probe on the ``(series_id, ts)`` primary key.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from netsight_backend.api.schemas import (
    DeviceDetail,
    DeviceSummary,
    InterfaceOut,
    Resolution,
    SeriesOut,
)
from netsight_common.metrics import UNITS, Metric

LOOKBACK = timedelta(minutes=10)

_SUMMARY_METRICS = [
    Metric.SNMP_UP,
    Metric.CPU_PCT,
    Metric.MEM_USED_PCT,
    Metric.PROBE_RTT_MS,
    Metric.PROBE_LOSS_PCT,
    Metric.UPTIME_S,
    Metric.IF_OPER_UP,
]
_INTERFACE_METRICS = [
    Metric.IF_OPER_UP,
    Metric.IF_IN_BPS,
    Metric.IF_OUT_BPS,
    Metric.IF_IN_UTIL_PCT,
    Metric.IF_OUT_UTIL_PCT,
]

_DEVICE_STATUS = """
WITH latest AS (
    SELECT s.device_id, s.metric, l.ts, l.value
    FROM series s
    CROSS JOIN LATERAL (
        SELECT x.ts, x.value
        FROM samples x
        WHERE x.series_id = s.id AND x.ts > now() - CAST(:lookback AS interval)
        ORDER BY x.ts DESC
        LIMIT 1
    ) l
    WHERE s.metric = ANY(:metrics) {series_filter}
),
per_device AS (
    SELECT device_id,
           max(ts)    FILTER (WHERE metric = 'snmp_up')        AS polled_at,
           max(value) FILTER (WHERE metric = 'snmp_up')        AS snmp_up,
           max(value) FILTER (WHERE metric = 'cpu_pct')        AS cpu_pct,
           max(value) FILTER (WHERE metric = 'mem_used_pct')   AS mem_used_pct,
           max(value) FILTER (WHERE metric = 'probe_rtt_ms')   AS rtt_ms,
           max(value) FILTER (WHERE metric = 'probe_loss_pct') AS loss_pct,
           max(value) FILTER (WHERE metric = 'uptime_s')       AS uptime_s,
           count(*)   FILTER (WHERE metric = 'if_oper_up')                  AS interfaces_total,
           count(*)   FILTER (WHERE metric = 'if_oper_up' AND value >= 0.5) AS interfaces_up
    FROM latest
    GROUP BY device_id
),
open_anomalies AS (
    SELECT device_id, count(*) AS n
    FROM anomalies
    WHERE ended_at IS NULL
    GROUP BY device_id
),
with_status AS (
    SELECT d.id, d.name, d.address, d.sys_name, d.sys_descr, d.agent, d.first_seen,
           d.last_seen, p.polled_at, p.cpu_pct, p.mem_used_pct, p.rtt_ms, p.loss_pct,
           p.uptime_s,
           coalesce(p.interfaces_total, 0) AS interfaces_total,
           coalesce(p.interfaces_up, 0)    AS interfaces_up,
           coalesce(o.n, 0)                AS open_anomalies,
           CASE
               WHEN p.polled_at IS NULL
                 OR p.polled_at < now() - CAST(:stale_after AS interval) THEN 'stale'
               WHEN p.snmp_up >= 0.5 THEN 'up'
               ELSE 'down'
           END AS status
    FROM devices d
    LEFT JOIN per_device p ON p.device_id = d.id
    LEFT JOIN open_anomalies o ON o.device_id = d.id
    {device_filter}
)
SELECT * FROM with_status
{where}
ORDER BY name
LIMIT :limit
"""


def _summary(row: Any) -> DeviceSummary:
    return DeviceSummary.model_validate(row, from_attributes=True)


async def list_devices(
    session: AsyncSession,
    *,
    stale_after: timedelta,
    query: str | None,
    status: str | None,
    after: str | None,
    limit: int,
) -> list[DeviceSummary]:
    where: list[str] = []
    params: dict[str, Any] = {
        "lookback": LOOKBACK,
        "metrics": [str(m) for m in _SUMMARY_METRICS],
        "stale_after": stale_after,
        "limit": limit,
    }
    if query:
        where.append(
            "(strpos(lower(name), lower(:query)) > 0 "
            "OR strpos(lower(coalesce(address, '')), lower(:query)) > 0)"
        )
        params["query"] = query
    if status:
        where.append("status = :status")
        params["status"] = status
    if after is not None:
        where.append("name > :after")
        params["after"] = after
    sql = _DEVICE_STATUS.format(
        series_filter="",
        device_filter="",
        where=("WHERE " + " AND ".join(where)) if where else "",
    )
    rows = (await session.execute(text(sql), params)).mappings().all()
    return [_summary(row) for row in rows]


async def get_device(
    session: AsyncSession, name: str, *, stale_after: timedelta
) -> DeviceDetail | None:
    device_id = await session.scalar(
        text("SELECT id FROM devices WHERE name = :name"), {"name": name}
    )
    if device_id is None:
        return None
    sql = _DEVICE_STATUS.format(
        series_filter="AND s.device_id = :device_id",
        device_filter="WHERE d.id = :device_id",
        where="",
    )
    row = (
        (
            await session.execute(
                text(sql),
                {
                    "lookback": LOOKBACK,
                    "metrics": [str(m) for m in _SUMMARY_METRICS],
                    "stale_after": stale_after,
                    "device_id": device_id,
                    "limit": 1,
                },
            )
        )
        .mappings()
        .one()
    )
    interfaces = await _interfaces(session, device_id)
    return DeviceDetail.model_validate(
        {**_summary(row).model_dump(), **row, "interfaces": interfaces}
    )


async def _interfaces(session: AsyncSession, device_id: int) -> list[InterfaceOut]:
    rows = (
        await session.execute(
            text(
                """
                SELECT i.id, i.name, i.if_index, i.description, i.speed_bps, s.metric, l.value
                FROM interfaces i
                LEFT JOIN series s ON s.interface_id = i.id AND s.metric = ANY(:metrics)
                LEFT JOIN LATERAL (
                    SELECT x.value
                    FROM samples x
                    WHERE x.series_id = s.id AND x.ts > now() - CAST(:lookback AS interval)
                    ORDER BY x.ts DESC
                    LIMIT 1
                ) l ON true
                WHERE i.device_id = :device_id
                ORDER BY i.if_index NULLS LAST, i.name
                """
            ),
            {
                "device_id": device_id,
                "metrics": [str(m) for m in _INTERFACE_METRICS],
                "lookback": LOOKBACK,
            },
        )
    ).all()
    found: dict[int, dict[str, Any]] = {}
    for row in rows:
        item = found.setdefault(
            row.id,
            {
                "name": row.name,
                "if_index": row.if_index,
                "description": row.description,
                "speed_bps": row.speed_bps,
                "oper_up": None,
                "in_bps": None,
                "out_bps": None,
                "in_util_pct": None,
                "out_util_pct": None,
            },
        )
        if row.metric is None or row.value is None:
            continue
        match row.metric:
            case Metric.IF_OPER_UP:
                item["oper_up"] = row.value >= 0.5
            case Metric.IF_IN_BPS:
                item["in_bps"] = row.value
            case Metric.IF_OUT_BPS:
                item["out_bps"] = row.value
            case Metric.IF_IN_UTIL_PCT:
                item["in_util_pct"] = row.value
            case Metric.IF_OUT_UTIL_PCT:
                item["out_util_pct"] = row.value
    return [InterfaceOut.model_validate(item) for item in found.values()]


# --------------------------------------------------------------------------- time series
@dataclass(frozen=True, slots=True)
class ResolutionSpec:
    name: Resolution
    bucket: timedelta | None
    max_span: timedelta | None
    """Longest range served at this resolution (bounds the response size)."""


RESOLUTIONS: dict[str, ResolutionSpec] = {
    "raw": ResolutionSpec("raw", None, timedelta(hours=24)),
    "5m": ResolutionSpec("5m", timedelta(minutes=5), timedelta(days=31)),
    "1h": ResolutionSpec("1h", timedelta(hours=1), None),
}
AUTO_RAW_MAX = timedelta(hours=6)
AUTO_5M_MAX = timedelta(days=7)


def pick_resolution(span: timedelta) -> ResolutionSpec:
    """Raw up to 6 h, 5-minute buckets up to 7 days, hourly beyond (architecture §5)."""
    if span <= AUTO_RAW_MAX:
        return RESOLUTIONS["raw"]
    if span <= AUTO_5M_MAX:
        return RESOLUTIONS["5m"]
    return RESOLUTIONS["1h"]


def align_down(moment: datetime, bucket: timedelta) -> datetime:
    """Start of the bucket containing ``moment`` (buckets are aligned to the Unix epoch)."""
    seconds = bucket.total_seconds()
    epoch = moment.timestamp()
    return moment - timedelta(seconds=epoch % seconds)


_SERIES = text(
    """
    SELECT s.id, s.metric, i.name AS interface
    FROM series s
    LEFT JOIN interfaces i ON i.id = s.interface_id
    WHERE s.device_id = :device_id
      AND s.metric = ANY(:metrics)
      AND (s.interface_id IS NULL OR CAST(:interface AS text) IS NULL OR i.name = :interface)
    ORDER BY s.metric, i.if_index NULLS FIRST, i.name
    """
)

_POINTS = {
    "raw": "SELECT series_id, ts, value AS v, NULL::float8 AS lo, NULL::float8 AS hi "
    "FROM samples WHERE series_id = ANY(:ids) AND ts >= :start AND ts < :end "
    "ORDER BY series_id, ts",
    "5m": "SELECT series_id, bucket AS ts, avg AS v, min AS lo, max AS hi "
    "FROM samples_5m WHERE series_id = ANY(:ids) AND bucket >= :start AND bucket < :end "
    "ORDER BY series_id, bucket",
    "1h": "SELECT series_id, bucket AS ts, avg AS v, min AS lo, max AS hi "
    "FROM samples_1h WHERE series_id = ANY(:ids) AND bucket >= :start AND bucket < :end "
    "ORDER BY series_id, bucket",
}


async def read_series(
    session: AsyncSession,
    *,
    device_id: int,
    metrics: list[str],
    interface: str | None,
    start: datetime,
    end: datetime,
    resolution: ResolutionSpec,
) -> list[SeriesOut]:
    series_rows = (
        await session.execute(
            _SERIES, {"device_id": device_id, "metrics": metrics, "interface": interface}
        )
    ).all()
    if not series_rows:
        return []
    query_start = align_down(start, resolution.bucket) if resolution.bucket else start
    points = (
        await session.execute(
            text(_POINTS[resolution.name]),
            {"ids": [r.id for r in series_rows], "start": query_start, "end": end},
        )
    ).all()
    columns: dict[int, dict[str, list[Any]]] = defaultdict(
        lambda: {"t": [], "v": [], "min": [], "max": []}
    )
    for p in points:
        col = columns[p.series_id]
        col["t"].append(int(p.ts.timestamp() * 1000))
        col["v"].append(p.v)
        col["min"].append(p.lo)
        col["max"].append(p.hi)
    out = []
    for r in series_rows:
        col = columns.get(r.id, {"t": [], "v": [], "min": [], "max": []})
        out.append(
            SeriesOut(
                metric=r.metric,
                interface=r.interface,
                unit=UNITS.get(Metric(r.metric), "") if r.metric in Metric else "",
                t=col["t"],
                v=col["v"],
                min=col["min"] if resolution.bucket else None,
                max=col["max"] if resolution.bucket else None,
            )
        )
    return out
