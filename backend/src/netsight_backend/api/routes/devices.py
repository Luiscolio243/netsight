"""Devices, their status and their time series."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import AwareDatetime
from sqlalchemy import text

from netsight_backend.api import queries
from netsight_backend.api.deps import Context, CurrentUser, Session
from netsight_backend.api.pagination import decode_cursor, encode_cursor
from netsight_backend.api.schemas import (
    DeviceDetail,
    DeviceStatus,
    DeviceSummary,
    MetricInfo,
    MetricsResponse,
    Page,
)
from netsight_common.metrics import INTERFACE_METRICS, UNITS, Metric
from netsight_common.timeutil import to_utc, utcnow

router = APIRouter(tags=["devices"])

MAX_METRICS_PER_REQUEST = 20


@router.get("/devices")
async def list_devices(
    *,
    _: CurrentUser,
    context: Context,
    session: Session,
    q: Annotated[str | None, Query(max_length=128, description="Name or address contains")] = None,
    device_status: Annotated[DeviceStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    cursor: str | None = None,
) -> Page[DeviceSummary]:
    after = decode_cursor(cursor, (str,))[0] if cursor else None
    items = await queries.list_devices(
        session,
        stale_after=timedelta(seconds=context.settings.stale_after_s),
        query=q,
        status=device_status,
        after=after,
        limit=limit + 1,
    )
    next_cursor = encode_cursor(items[limit - 1].name) if len(items) > limit else None
    return Page[DeviceSummary](items=items[:limit], next_cursor=next_cursor)


@router.get("/devices/{name}", responses={404: {"description": "Unknown device"}})
async def get_device(name: str, _: CurrentUser, context: Context, session: Session) -> DeviceDetail:
    device = await queries.get_device(
        session, name, stale_after=timedelta(seconds=context.settings.stale_after_s)
    )
    if device is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown device")
    return device


@router.get(
    "/devices/{name}/metrics",
    responses={
        404: {"description": "Unknown device"},
        422: {"description": "Invalid range, resolution or metric"},
    },
)
async def device_metrics(
    *,
    name: str,
    _: CurrentUser,
    session: Session,
    metric: Annotated[list[str], Query(min_length=1, max_length=MAX_METRICS_PER_REQUEST)],
    start: Annotated[AwareDatetime | None, Query(description="Default: end - 1 hour")] = None,
    end: Annotated[AwareDatetime | None, Query(description="Default: now")] = None,
    interface: Annotated[str | None, Query(max_length=128)] = None,
    resolution: Literal["auto", "raw", "5m", "1h"] = "auto",
) -> MetricsResponse:
    """Time series of a device, at a resolution suited to the range.

    `auto` serves raw samples up to 6 hours, 5-minute buckets up to 7 days and hourly
    buckets beyond. Interface metrics return one series per interface unless
    `interface` selects one.
    """
    unknown = sorted(set(metric) - {m.value for m in Metric})
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"unknown metric(s): {unknown}")
    end_at = to_utc(end) if end else utcnow()
    start_at = to_utc(start) if start else end_at - timedelta(hours=1)
    if start_at >= end_at:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "start must be before end")
    span = end_at - start_at
    spec = (
        queries.pick_resolution(span) if resolution == "auto" else queries.RESOLUTIONS[resolution]
    )
    if spec.max_span is not None and span > spec.max_span:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"range too long for resolution {spec.name} (max {spec.max_span})",
        )
    device_id = await session.scalar(
        text("SELECT id FROM devices WHERE name = :name"), {"name": name}
    )
    if device_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown device")
    series = await queries.read_series(
        session,
        device_id=device_id,
        metrics=sorted(set(metric)),
        interface=interface,
        start=start_at,
        end=end_at,
        resolution=spec,
    )
    return MetricsResponse(
        device=name, resolution=spec.name, start=start_at, end=end_at, series=series
    )


@router.get("/meta/metrics", tags=["meta"])
async def metric_catalogue(_: CurrentUser) -> list[MetricInfo]:
    """Every metric the collectors produce, with its unit."""
    return [
        MetricInfo(
            name=m.value,
            unit=UNITS[m],
            scope="interface" if m in INTERFACE_METRICS else "device",
        )
        for m in Metric
    ]
