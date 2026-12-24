"""Anomalies, alerts and syslog events, newest first, with keyset pagination."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import AwareDatetime
from sqlalchemy import and_, or_, select, tuple_

from netsight_backend.api.deps import CurrentUser, Session
from netsight_backend.api.pagination import decode_cursor, encode_cursor
from netsight_backend.api.schemas import (
    AlertOut,
    AnomalyOut,
    DeliveryOut,
    Page,
    Severity,
    SyslogOut,
)
from netsight_backend.db.models import (
    Alert,
    Anomaly,
    Device,
    Interface,
    Notification,
    SyslogEvent,
)

router = APIRouter(tags=["events"])

Limit = Annotated[int, Query(ge=1, le=500)]
Start = Annotated[AwareDatetime | None, Query(description="Only events overlapping [start, end)")]
End = Annotated[AwareDatetime | None, Query()]
DeviceName = Annotated[str | None, Query(alias="device", max_length=128)]


@router.get("/anomalies")
async def list_anomalies(
    *,
    _: CurrentUser,
    session: Session,
    device: DeviceName = None,
    metric: Annotated[str | None, Query(max_length=64)] = None,
    severity: Annotated[list[Severity] | None, Query()] = None,
    source: Annotated[str | None, Query(max_length=64)] = None,
    state: Literal["open", "closed", "all"] = "all",
    start: Start = None,
    end: End = None,
    limit: Limit = 100,
    cursor: str | None = None,
) -> Page[AnomalyOut]:
    query = (
        select(Anomaly, Device.name.label("device"), Interface.name.label("interface"))
        .join(Device, Device.id == Anomaly.device_id)
        .outerjoin(Interface, Interface.id == Anomaly.interface_id)
    )
    if device is not None:
        query = query.where(Device.name == device)
    if metric is not None:
        query = query.where(Anomaly.metric == metric)
    if severity:
        query = query.where(Anomaly.severity.in_(severity))
    if source is not None:
        query = query.where(Anomaly.source == source)
    if state == "open":
        query = query.where(Anomaly.ended_at.is_(None))
    elif state == "closed":
        query = query.where(Anomaly.ended_at.is_not(None))
    if (s := start) is not None:
        query = query.where(or_(Anomaly.ended_at.is_(None), Anomaly.ended_at >= s))
    if (e := end) is not None:
        query = query.where(Anomaly.started_at < e)
    if cursor:
        c_ts, c_id = decode_cursor(cursor, (datetime, int))
        query = query.where(tuple_(Anomaly.started_at, Anomaly.id) < tuple_(c_ts, c_id))
    query = query.order_by(Anomaly.started_at.desc(), Anomaly.id.desc()).limit(limit + 1)
    rows = (await session.execute(query)).all()
    items = [
        AnomalyOut.model_validate(
            {
                "id": a.id,
                "device": device_name,
                "interface": interface_name,
                "metric": a.metric,
                "kind": a.kind,
                "source": a.source,
                "severity": a.severity,
                "score": a.score,
                "started_at": a.started_at,
                "ended_at": a.ended_at,
                "detected_at": a.detected_at,
                "summary": a.summary,
                "details": a.details,
            }
        )
        for a, device_name, interface_name in rows[:limit]
    ]
    next_cursor = encode_cursor(items[-1].started_at, items[-1].id) if len(rows) > limit else None
    return Page[AnomalyOut](items=items, next_cursor=next_cursor)


@router.get("/alerts")
async def list_alerts(
    *,
    _: CurrentUser,
    session: Session,
    device: DeviceName = None,
    severity: Annotated[list[Severity] | None, Query()] = None,
    alert_status: Annotated[Literal["firing", "resolved"] | None, Query(alias="status")] = None,
    start: Start = None,
    end: End = None,
    limit: Limit = 100,
    cursor: str | None = None,
) -> Page[AlertOut]:
    query = (
        select(Alert, Device.name.label("device"), Interface.name.label("interface"))
        .outerjoin(Device, Device.id == Alert.device_id)
        .outerjoin(Interface, Interface.id == Alert.interface_id)
    )
    if device is not None:
        query = query.where(Device.name == device)
    if severity:
        query = query.where(Alert.severity.in_(severity))
    if alert_status is not None:
        query = query.where(Alert.status == alert_status)
    if (s := start) is not None:
        query = query.where(or_(Alert.resolved_at.is_(None), Alert.resolved_at >= s))
    if (e := end) is not None:
        query = query.where(Alert.fired_at < e)
    if cursor:
        c_ts, c_id = decode_cursor(cursor, (datetime, int))
        query = query.where(tuple_(Alert.fired_at, Alert.id) < tuple_(c_ts, c_id))
    query = query.order_by(Alert.fired_at.desc(), Alert.id.desc()).limit(limit + 1)
    fetched = (await session.execute(query)).all()
    rows = fetched[:limit]
    deliveries: dict[int, list[DeliveryOut]] = {a.id: [] for a, _, _ in rows}
    if deliveries:
        notices = await session.scalars(
            select(Notification)
            .where(Notification.alert_id.in_(deliveries))
            .order_by(Notification.alert_id, Notification.id)
        )
        for n in notices:
            latency = None
            if n.notified_at is not None and n.sample_ingested_at is not None:
                latency = round((n.notified_at - n.sample_ingested_at).total_seconds(), 3)
            deliveries[n.alert_id].append(
                DeliveryOut.model_validate(
                    {
                        "id": n.id,
                        "kind": n.kind,
                        "channel": n.channel,
                        "status": n.status,
                        "attempts": n.attempts,
                        "created_at": n.created_at,
                        "notified_at": n.notified_at,
                        "latency_s": latency,
                        "error": n.error,
                    }
                )
            )
    items = [
        AlertOut.model_validate(
            {
                "id": a.id,
                "anomaly_id": a.anomaly_id,
                "device": device_name,
                "interface": interface_name,
                "metric": a.metric,
                "kind": a.kind,
                "rule": a.rule,
                "severity": a.severity,
                "status": a.status,
                "title": a.title,
                "message": a.message,
                "occurrences": a.occurrences,
                "channels": a.channels,
                "fired_at": a.fired_at,
                "resolved_at": a.resolved_at,
                "deliveries": deliveries[a.id],
            }
        )
        for a, device_name, interface_name in rows
    ]
    more = len(fetched) > limit
    next_cursor = encode_cursor(items[-1].fired_at, items[-1].id) if more else None
    return Page[AlertOut](items=items, next_cursor=next_cursor)


@router.get("/syslog")
async def list_syslog(
    *,
    _: CurrentUser,
    session: Session,
    device: DeviceName = None,
    max_severity: Annotated[
        int | None, Query(ge=0, le=7, description="0 = emergency ... 7 = debug")
    ] = None,
    q: Annotated[str | None, Query(max_length=128, description="Message contains")] = None,
    start: Start = None,
    end: End = None,
    limit: Limit = 100,
    cursor: str | None = None,
) -> Page[SyslogOut]:
    query = select(SyslogEvent, Device.name.label("device")).outerjoin(
        Device, Device.id == SyslogEvent.device_id
    )
    if device is not None:
        query = query.where(Device.name == device)
    if max_severity is not None:
        query = query.where(SyslogEvent.severity <= max_severity)
    if q:
        query = query.where(SyslogEvent.message.contains(q, autoescape=True))
    if (s := start) is not None:
        query = query.where(SyslogEvent.ts >= s)
    if (e := end) is not None:
        query = query.where(SyslogEvent.ts < e)
    if cursor:
        c_ts, c_id = decode_cursor(cursor, (datetime, str))
        try:
            c_uuid = uuid.UUID(c_id)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid cursor") from exc
        query = query.where(
            or_(
                SyslogEvent.ts < c_ts,
                and_(SyslogEvent.ts == c_ts, SyslogEvent.event_id < c_uuid),
            )
        )
    query = query.order_by(SyslogEvent.ts.desc(), SyslogEvent.event_id.desc()).limit(limit + 1)
    rows = (await session.execute(query)).all()
    items = [
        SyslogOut(
            event_id=e.event_id,
            ts=e.ts,
            received_at=e.received_at,
            device=device_name,
            source_ip=str(e.source_ip),
            facility=e.facility,
            severity=e.severity,
            hostname=e.hostname,
            app=e.app,
            message=e.message,
        )
        for e, device_name in rows[:limit]
    ]
    next_cursor = (
        encode_cursor(items[-1].ts, str(items[-1].event_id)) if len(rows) > limit else None
    )
    return Page[SyslogOut](items=items, next_cursor=next_cursor)
