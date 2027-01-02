"""Database side of the alerter (asyncpg): alert state, the notification outbox, context.

Every state change runs in one transaction: the alert row is locked, updated, and the
notices it owes are inserted into ``notifications`` (the outbox) before commit. Delivery
happens after commit and claims each row first, so a notice is attempted by one delivery
at a time, and a crash between commit and delivery leaves it pending for the retry loop.
Locks are always taken alert first, then its ``alert_anomalies`` rows.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

import asyncpg
import numpy as np

from netsight_backend.alerts.rules import Rule
from netsight_common.metrics import Metric
from netsight_common.schemas import AnomalyEvent

Action = Literal[
    "fired", "absorbed", "grouped", "reopened", "duplicate", "resolved", "still_open", "no_alert"
]
NoticeKind = Literal["fired", "escalated", "reopened", "resolved"]
SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}
TRAFFIC_METRICS = frozenset(
    {Metric.IF_IN_BPS, Metric.IF_OUT_BPS, Metric.IF_IN_UTIL_PCT, Metric.IF_OUT_UTIL_PCT}
)
"""What a link going down takes with it. Errors and discards are left out on purpose: they
do not follow from the link being down, and a burst as it returns can be a bad cable."""

_SEEN = "SELECT alert_id FROM alert_anomalies WHERE anomaly_id = $1"
_ANOMALY = "SELECT device_id, interface_id, ended_at FROM anomalies WHERE id = $1"
_FIND = """
SELECT id, status, severity, channels
FROM alerts
WHERE dedup_key = $1 AND (status = 'firing' OR resolved_at > $2)
ORDER BY (status = 'firing') DESC, resolved_at DESC NULLS FIRST, id DESC
LIMIT 1
FOR UPDATE
"""
_INSERT_ALERT = """
INSERT INTO alerts (anomaly_id, device_id, interface_id, metric, kind, rule, dedup_key,
                    severity, status, title, message, fired_at, channels, updated_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, 'firing', $9, $10, $11, $12::text[], $11)
RETURNING id
"""
_LINK = "INSERT INTO alert_anomalies (anomaly_id, alert_id, added_at) VALUES ($1, $2, $3)"
_FOLLOW = """
INSERT INTO alert_anomalies (anomaly_id, alert_id, added_at, open) VALUES ($1, $2, $3, false)
"""
_ABSORB = "UPDATE alerts SET occurrences = occurrences + 1, updated_at = $2 WHERE id = $1"
_REOPEN = """
UPDATE alerts
SET status = 'firing', resolved_at = NULL, occurrences = occurrences + 1, updated_at = $2
WHERE id = $1
"""
_CANCEL_RESOLVED = """
UPDATE notifications SET status = 'cancelled', error = 'alert reopened'
WHERE alert_id = $1 AND kind = 'resolved' AND status = 'pending'
"""
_LAST_SENT = """
SELECT kind FROM notifications WHERE alert_id = $1 AND status = 'sent' ORDER BY id DESC LIMIT 1
"""
_LAST_OWED = """
SELECT kind FROM notifications
WHERE alert_id = $1 AND status IN ('pending', 'sent') ORDER BY id DESC LIMIT 1
"""
_HAS_NOTICES = "SELECT EXISTS (SELECT 1 FROM notifications WHERE alert_id = $1)"
_ESCALATE = """
UPDATE alerts SET severity = $2, rule = $3, anomaly_id = $4, kind = $5, title = $6, message = $7
WHERE id = $1
"""
_ADD_CHANNELS = """
UPDATE alerts SET channels = ARRAY(SELECT DISTINCT c FROM unnest(channels || $2::text[]) AS c
                                   ORDER BY c)
WHERE id = $1
"""
_INSERT_NOTICES = """
INSERT INTO notifications (alert_id, anomaly_id, kind, channel, sample_ingested_at,
                           created_at, next_attempt_at)
SELECT $1, $2, $3, c, $4, $5, $6 FROM unnest($7::text[]) AS c
RETURNING id
"""
_LINK_OF = "SELECT alert_id FROM alert_anomalies WHERE anomaly_id = $1 AND open"
_LOCK_ALERT = "SELECT id, status, channels FROM alerts WHERE id = $1 FOR UPDATE"
_UNLINK = "UPDATE alert_anomalies SET open = false WHERE anomaly_id = $1 AND open"
_STILL_OPEN = "SELECT EXISTS (SELECT 1 FROM alert_anomalies WHERE alert_id = $1 AND open)"
_RESOLVE = """
UPDATE alerts
SET status = 'resolved', resolved_at = greatest(fired_at, $2), updated_at = $3
WHERE id = $1
"""
_ENDED_LINKS = """
SELECT aa.anomaly_id, an.ended_at
FROM alert_anomalies aa JOIN anomalies an ON an.id = aa.anomaly_id
WHERE aa.open AND an.ended_at < $1
ORDER BY an.ended_at
LIMIT $2
"""
_MISSED = """
SELECT an.id, d.name AS device, i.name AS interface, an.metric, an.kind, an.severity, an.score,
       (an.details->>'value')::float8 AS value, (an.details->>'expected')::float8 AS expected,
       an.started_at, an.detected_at, an.summary
FROM anomalies an
JOIN devices d ON d.id = an.device_id
LEFT JOIN interfaces i ON i.id = an.interface_id
WHERE an.source = 'detector' AND an.detected_at >= $1 AND an.detected_at < $2
  AND NOT EXISTS (SELECT 1 FROM alert_anomalies aa WHERE aa.anomaly_id = an.id)
ORDER BY an.id
"""
_CLAIM_NEW = """
UPDATE notifications SET attempts = attempts + 1, next_attempt_at = $2
WHERE id = ANY($1::bigint[]) AND status = 'pending' AND attempts = 0
RETURNING id
"""
_CLAIM_DUE = """
UPDATE notifications SET attempts = attempts + 1, next_attempt_at = $2
WHERE id IN (
    SELECT id FROM notifications
    WHERE status = 'pending' AND next_attempt_at <= $1
    ORDER BY next_attempt_at
    LIMIT $3
    FOR UPDATE SKIP LOCKED
)
RETURNING id
"""
_SENT = """
UPDATE notifications SET status = 'sent', notified_at = $2, error = NULL
WHERE id = $1 AND status = 'pending'
RETURNING kind, channel, sample_ingested_at
"""
_FAILED = """
UPDATE notifications
SET status = CASE WHEN attempts >= $3 THEN 'failed' ELSE 'pending' END, error = $2,
    next_attempt_at = $4
WHERE id = $1 AND status = 'pending'
RETURNING status
"""
_NOTICE = """
SELECT n.id, n.kind, n.channel, n.status AS notice_status, n.attempts, n.anomaly_id,
       a.id AS alert_id, a.severity, a.status, a.title, a.occurrences, a.fired_at,
       a.resolved_at, a.device_id, d.name AS device
FROM notifications n
JOIN alerts a ON a.id = n.alert_id
LEFT JOIN devices d ON d.id = a.device_id
WHERE n.id = $1
"""
_FACTS = """
SELECT an.id, an.metric, an.kind, an.severity, an.score, an.started_at, an.ended_at,
       an.detected_at, an.summary, an.details, an.interface_id, i.name AS interface
FROM anomalies an LEFT JOIN interfaces i ON i.id = an.interface_id
WHERE an.id = $1
"""
_SAMPLES = """
SELECT coalesce(array_agg(extract(epoch FROM sm.ts)::float8 ORDER BY sm.ts), '{}'),
       coalesce(array_agg(sm.value ORDER BY sm.ts), '{}')
FROM series s JOIN samples sm ON sm.series_id = s.id
WHERE s.device_id = $1 AND s.interface_id IS NOT DISTINCT FROM $2 AND s.metric = $3
  AND sm.ts >= $4 AND sm.ts < $5
"""
_SYSLOG = """
SELECT ts, app, message FROM syslog_events
WHERE device_id = $1 AND ts >= $2 AND ts <= $3
ORDER BY ts DESC
LIMIT $4
"""


def dedup_key(device: str, interface: str | None, metric: str) -> str:
    """One alert per series: device, interface (if any) and metric."""
    return f"{device}|{interface or ''}|{metric}"


def title_of(summary: str) -> str:
    """The summary up to its first colon: "Enlace Te0/0/2 caído"."""
    return summary.split(":", 1)[0].strip()[:200]


@dataclass(slots=True)
class Outcome:
    action: Action
    alert_id: int | None = None
    immediate: list[int] = field(default_factory=list)
    """Notices to deliver now (fired, escalated, reopened)."""
    scheduled: list[int] = field(default_factory=list)
    """Notices that wait for their ``next_attempt_at`` (resolved)."""
    late: bool = False
    """The anomaly had already ended: recorded, nobody notified."""


@dataclass(frozen=True, slots=True)
class AnomalyFacts:
    id: int
    metric: str
    kind: str
    severity: str
    score: float | None
    started_at: datetime
    ended_at: datetime | None
    detected_at: datetime
    summary: str
    interface_id: int | None
    interface: str | None
    value: float | None
    expected: float | None
    closed_value: float | None


@dataclass(frozen=True, slots=True)
class Series:
    t: np.ndarray
    """Epoch seconds."""
    x: np.ndarray


@dataclass(frozen=True, slots=True)
class NoticeContext:
    notification_id: int
    kind: NoticeKind
    channel: str
    pending: bool
    attempts: int
    alert_id: int
    severity: str
    alert_status: str
    title: str
    occurrences: int
    fired_at: datetime
    resolved_at: datetime | None
    device: str
    anomaly: AnomalyFacts | None
    syslog: list[tuple[datetime, str | None, str]]
    window: tuple[datetime, datetime]
    today: Series | None
    yesterday: Series | None


@dataclass(frozen=True, slots=True)
class Delivered:
    kind: NoticeKind
    channel: str
    sample_ingested_at: datetime | None


def _facts(row: Any) -> AnomalyFacts:
    details = row["details"]
    if isinstance(details, str):
        details = json.loads(details)
    details = details if isinstance(details, dict) else {}

    def number(name: str) -> float | None:
        value = details.get(name)
        return float(value) if isinstance(value, int | float) else None

    return AnomalyFacts(
        id=row["id"],
        metric=row["metric"] or "",
        kind=row["kind"] or "",
        severity=row["severity"],
        score=row["score"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        detected_at=row["detected_at"],
        summary=row["summary"],
        interface_id=row["interface_id"],
        interface=row["interface"],
        value=number("value"),
        expected=number("expected"),
        closed_value=number("closed_value"),
    )


class AlertStore:
    def __init__(self, pool: asyncpg.Pool, *, lease_s: float = 60.0) -> None:
        self._pool = pool
        self._lease = timedelta(seconds=lease_s)

    @classmethod
    async def connect(cls, dsn: str, *, pool_size: int = 4, lease_s: float = 60.0) -> AlertStore:
        pool = await asyncpg.create_pool(dsn, min_size=1, max_size=pool_size)
        return cls(pool, lease_s=lease_s)

    async def close(self) -> None:
        await self._pool.close()

    # -- state changes --------------------------------------------------------------------
    async def apply_opened(
        self,
        event: AnomalyEvent,
        rule: Rule,
        *,
        cooldown_s: float,
        resolve_hold_s: float,
        now: datetime,
    ) -> Outcome:
        """Fire a new alert for the anomaly's series, or fold the anomaly into the alert that
        is firing (or resolved less than ``cooldown_s`` ago) for it. A traffic anomaly on an
        interface whose link alert is firing (or resolved less than ``resolve_hold_s``
        ago) is grouped under that alert instead, without a notice."""
        async with self._pool.acquire() as connection, connection.transaction():
            seen = await connection.fetchval(_SEEN, event.anomaly_id)
            if seen is not None:
                return Outcome("duplicate", seen)
            anomaly = await connection.fetchrow(_ANOMALY, event.anomaly_id)
            if anomaly is None or anomaly["device_id"] is None:
                return Outcome("no_alert")
            link = await self._link_alert(
                connection, event, now - timedelta(seconds=resolve_hold_s)
            )
            if link is not None:
                # The interface is down (or just came back): its traffic falling with it
                # is a symptom. Group it under the link's alert without a notice; it does
                # not keep that alert open, the link coming back resolves it.
                await connection.execute(_FOLLOW, event.anomaly_id, link, now)
                await connection.execute(_ABSORB, link, now)
                return Outcome("grouped", link)
            key = dedup_key(event.device, event.interface, event.metric)
            # Already over: the alerter is catching up after downtime, or its "closed"
            # event was handled first. Record it for the history, but tell nobody about
            # something that ended while we were not looking.
            late = anomaly["ended_at"] is not None
            row = await connection.fetchrow(_FIND, key, now - timedelta(seconds=cooldown_s))
            if (
                row is not None
                and row["status"] == "resolved"
                and rule.channels
                and not late
                and not await connection.fetchval(_HAS_NOTICES, row["id"])
            ):
                # That alert was only recorded, after the fact. The cooldown spares the
                # operator repeated notices; it must not swallow the first one.
                row = None
            if row is None:
                outcome = await self._fire(
                    connection, event, rule, anomaly, key, now, notify=not late
                )
            else:
                outcome = await self._fold(connection, event, rule, row, now, notify=not late)
            if late:
                closed = await self._close(
                    connection, event.anomaly_id, anomaly["ended_at"], now, resolve_hold_s
                )
                outcome.scheduled.extend(closed.scheduled)
                outcome.late = True
            return outcome

    @staticmethod
    async def _link_alert(connection: Any, event: AnomalyEvent, since: datetime) -> int | None:
        """For a traffic anomaly, the alert of its interface's link, if that is firing or
        resolved after ``since``; ``None`` for any other metric."""
        if event.interface is None or event.metric not in TRAFFIC_METRICS:
            return None
        key = dedup_key(event.device, event.interface, Metric.IF_OPER_UP)
        row = await connection.fetchrow(_FIND, key, since)
        return None if row is None else int(row["id"])

    async def _fire(  # noqa: PLR0917
        self, connection: Any, event: AnomalyEvent, rule: Rule, anomaly: Any, key: str,
        now: datetime, *, notify: bool,
    ) -> Outcome:  # fmt: skip
        channels: list[str] = list(rule.channels) if notify else []
        # A late one fired, as far as history goes, when the detector saw it.
        fired_at = now if notify else event.detected_at
        alert_id: int = await connection.fetchval(
            _INSERT_ALERT,
            event.anomaly_id,
            anomaly["device_id"],
            anomaly["interface_id"],
            event.metric,
            event.kind,
            rule.name,
            key,
            event.severity,
            title_of(event.summary),
            event.summary,
            fired_at,
            channels,
        )
        await connection.execute(_LINK, event.anomaly_id, alert_id, now)
        ids = await self._notices(connection, alert_id, event, "fired", channels, now)
        return Outcome("fired", alert_id, immediate=ids)

    async def _fold(
        self, connection: Any, event: AnomalyEvent, rule: Rule, row: Any, now: datetime,
        *, notify: bool,
    ) -> Outcome:  # fmt: skip
        alert_id: int = row["id"]
        await connection.execute(_LINK, event.anomaly_id, alert_id, now)
        tell_reopened = False
        if row["status"] == "firing":
            await connection.execute(_ABSORB, alert_id, now)
            action: Action = "absorbed"
        else:
            await connection.execute(_CANCEL_RESOLVED, alert_id)
            # Only an operator who was already told "resolved" hears that it came back.
            tell_reopened = await connection.fetchval(_LAST_SENT, alert_id) == "resolved"
            await connection.execute(_REOPEN, alert_id, now)
            action = "reopened"
        escalated = SEVERITY_RANK[event.severity] > SEVERITY_RANK[row["severity"]]
        if escalated:
            await connection.execute(
                _ESCALATE,
                alert_id,
                event.severity,
                rule.name,
                event.anomaly_id,
                event.kind,
                title_of(event.summary),
                event.summary,
            )
        kind: NoticeKind
        if not notify:
            return Outcome(action, alert_id)
        if tell_reopened:
            kind, channels = "reopened", sorted({*row["channels"], *rule.channels})
        elif escalated:
            kind, channels = "escalated", list(rule.channels)
        else:
            return Outcome(action, alert_id)
        await connection.execute(_ADD_CHANNELS, alert_id, channels)
        ids = await self._notices(connection, alert_id, event, kind, channels, now)
        return Outcome(action, alert_id, immediate=ids)

    async def apply_closed(
        self, anomaly_id: int, *, ended_at: datetime, resolve_hold_s: float, now: datetime
    ) -> Outcome:
        """Close the anomaly's link; resolve its alert when no anomaly is left open."""
        async with self._pool.acquire() as connection, connection.transaction():
            return await self._close(connection, anomaly_id, ended_at, now, resolve_hold_s)

    async def _close(
        self, connection: Any, anomaly_id: int, ended_at: datetime, now: datetime, hold_s: float
    ) -> Outcome:
        alert_id = await connection.fetchval(_LINK_OF, anomaly_id)
        if alert_id is None:
            return Outcome("no_alert")
        alert = await connection.fetchrow(_LOCK_ALERT, alert_id)
        await connection.execute(_UNLINK, anomaly_id)
        if alert["status"] != "firing" or await connection.fetchval(_STILL_OPEN, alert_id):
            return Outcome("still_open", alert_id)
        await connection.execute(_RESOLVE, alert_id, ended_at, now)
        if await connection.fetchval(_LAST_OWED, alert_id) == "resolved":
            # The operator already knows it as resolved and never heard that it came back.
            return Outcome("resolved", alert_id)
        rows = await connection.fetch(
            _INSERT_NOTICES,
            alert_id,
            anomaly_id,
            "resolved",
            None,
            now,
            now + timedelta(seconds=hold_s),
            list(alert["channels"]),
        )
        return Outcome("resolved", alert_id, scheduled=[r["id"] for r in rows])

    async def _notices(  # noqa: PLR0917
        self,
        connection: Any,
        alert_id: int,
        event: AnomalyEvent,
        kind: NoticeKind,
        channels: list[str],
        now: datetime,
    ) -> list[int]:
        if not channels:
            return []
        # Due only after the lease: the immediate path claims them first; if the process
        # dies before it does, the retry loop picks them up then.
        rows = await connection.fetch(
            _INSERT_NOTICES,
            alert_id,
            event.anomaly_id,
            kind,
            event.sample_ingested_at,
            now,
            now + self._lease,
            channels,
        )
        return [r["id"] for r in rows]

    async def sweep(
        self, *, now: datetime, grace_s: float, resolve_hold_s: float, limit: int = 100
    ) -> list[Outcome]:
        """Close links whose anomaly ended more than ``grace_s`` ago without a "closed"
        event reaching us (the detector closes leftovers in the database on restart)."""
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(_ENDED_LINKS, now - timedelta(seconds=grace_s), limit)
        outcomes = []
        for row in rows:
            async with self._pool.acquire() as connection, connection.transaction():
                outcomes.append(
                    await self._close(
                        connection, row["anomaly_id"], row["ended_at"], now, resolve_hold_s
                    )
                )
        return outcomes

    async def missed(self, *, since: datetime, until: datetime) -> list[AnomalyEvent]:
        """The "opened" events of anomalies the detector stored between ``since`` and
        ``until`` that belong to no alert, oldest first (the order it publishes in).

        Either the event was lost or a rule dropped the anomaly: nothing in the database
        tells the two apart, so the caller applies the rules again."""
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(_MISSED, since, until)
        return [
            AnomalyEvent(
                event="opened",
                anomaly_id=r["id"],
                device=r["device"],
                interface=r["interface"],
                metric=r["metric"],
                kind=r["kind"],
                severity=r["severity"],
                score=r["score"],
                value=r["value"],
                expected=r["expected"],
                started_at=r["started_at"],
                detected_at=r["detected_at"],
                # Not stored; detection follows it within milliseconds.
                sample_ingested_at=r["detected_at"],
                summary=r["summary"],
            )
            for r in rows
        ]

    # -- delivery bookkeeping -------------------------------------------------------------
    async def claim_new(self, ids: list[int], *, now: datetime) -> list[int]:
        """Claim notices nobody tried yet (the immediate path after a state change)."""
        if not ids:
            return []
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(_CLAIM_NEW, ids, now + self._lease)
        return [r["id"] for r in rows]

    async def claim_due(self, *, now: datetime, limit: int = 20) -> list[int]:
        """Claim pending notices whose time has come: retries, held "resolved" notices and
        orphans of a crash."""
        async with self._pool.acquire() as connection:
            rows = await connection.fetch(_CLAIM_DUE, now, now + self._lease, limit)
        return [r["id"] for r in rows]

    async def mark_sent(self, notification_id: int, *, at: datetime) -> Delivered | None:
        async with self._pool.acquire() as connection:
            row = await connection.fetchrow(_SENT, notification_id, at)
        if row is None:
            return None
        return Delivered(row["kind"], row["channel"], row["sample_ingested_at"])

    async def mark_failed(
        self, notification_id: int, *, error: str, max_attempts: int, retry_at: datetime
    ) -> str | None:
        """Record a failed attempt; returns the new status (``pending`` or ``failed``)."""
        async with self._pool.acquire() as connection:
            status: str | None = await connection.fetchval(
                _FAILED, notification_id, error[:500], max_attempts, retry_at
            )
        return status

    # -- context --------------------------------------------------------------------------
    async def context(
        self,
        notification_id: int,
        *,
        now: datetime,
        window_s: float,
        syslog_before_s: float = 600.0,
        syslog_lines: int = 3,
    ) -> NoticeContext | None:
        """Everything a notice shows, read at delivery time."""
        async with self._pool.acquire() as connection:
            n = await connection.fetchrow(_NOTICE, notification_id)
            if n is None:
                return None
            anomaly = None
            if n["anomaly_id"] is not None:
                row = await connection.fetchrow(_FACTS, n["anomaly_id"])
                anomaly = _facts(row) if row is not None else None
            # A retry hours later still shows the anomaly, not whatever came after it.
            end = now
            if anomaly is not None:
                end = min(now, anomaly.detected_at + timedelta(seconds=window_s / 3))
            window = (end - timedelta(seconds=window_s), end)
            today = yesterday = None
            syslog: list[tuple[datetime, str | None, str]] = []
            if anomaly is not None and n["device_id"] is not None and n["kind"] != "resolved":
                day = timedelta(days=1)
                today = await self._series(connection, n["device_id"], anomaly, *window)
                yesterday = await self._series(
                    connection, n["device_id"], anomaly, window[0] - day, window[1] - day
                )
                rows = await connection.fetch(
                    _SYSLOG,
                    n["device_id"],
                    anomaly.started_at - timedelta(seconds=syslog_before_s),
                    end,
                    syslog_lines,
                )
                syslog = [(r["ts"], r["app"], r["message"]) for r in reversed(rows)]
        return NoticeContext(
            notification_id=n["id"],
            kind=n["kind"],
            channel=n["channel"],
            pending=n["notice_status"] == "pending",
            attempts=n["attempts"],
            alert_id=n["alert_id"],
            severity=n["severity"],
            alert_status=n["status"],
            title=n["title"],
            occurrences=n["occurrences"],
            fired_at=n["fired_at"],
            resolved_at=n["resolved_at"],
            device=n["device"] or "?",
            anomaly=anomaly,
            syslog=syslog,
            window=window,
            today=today,
            yesterday=yesterday,
        )

    @staticmethod
    async def _series(
        connection: Any, device_id: int, anomaly: AnomalyFacts, start: datetime, end: datetime
    ) -> Series:
        row = await connection.fetchrow(
            _SAMPLES, device_id, anomaly.interface_id, anomaly.metric, start, end
        )
        t, x = (row[0], row[1]) if row is not None else ([], [])
        return Series(np.asarray(t, dtype=np.float64), np.asarray(x, dtype=np.float64))
