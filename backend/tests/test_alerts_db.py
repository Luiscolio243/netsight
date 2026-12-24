"""AlertStore against TimescaleDB: dedup, cooldown, held resolutions, the outbox."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from netsight_backend.alerts.rules import Rule
from netsight_backend.alerts.store import AlertStore, Outcome
from netsight_backend.detection.describe import Severity
from netsight_backend.detection.store import DetectorStore, NewAnomaly
from netsight_backend.ingest.store import IngestStore
from netsight_common.schemas import AnomalyEvent, MetricBatch, Sample, SyslogEvent
from netsight_ml.datasets import SeriesKey

T0 = datetime(2026, 12, 20, 12, tzinfo=UTC)
KEY = SeriesKey("r1", "Gi0/1", "if_in_bps")
CRITICAL = Rule(name="criticas", channels=("telegram", "email"))
WARNING = Rule(name="advertencias", channels=("email",))
HOLD = 300.0
COOLDOWN = 900.0


@pytest.fixture
async def alerts(
    database_url: str, store: IngestStore, connection: asyncpg.Connection
) -> AsyncIterator[AlertStore]:
    batches = [
        MetricBatch(
            device="r1",
            ts=T0 - timedelta(days=1, hours=3) + timedelta(minutes=i),
            source="sim",
            agent="test",
            samples=(Sample(metric="if_in_bps", value=1e6 + i, interface="Gi0/1"),),
        )
        for i in range(0, 27 * 60, 10)
    ]
    await store.write_metrics(batches)
    s = await AlertStore.connect(database_url, pool_size=2, lease_s=60)
    try:
        yield s
    finally:
        await s.close()


@pytest.fixture
async def detector(database_url: str) -> AsyncIterator[DetectorStore]:
    s = await DetectorStore.connect(database_url, pool_size=2)
    try:
        yield s
    finally:
        await s.close()


async def _anomaly(
    detector: DetectorStore, at: datetime, severity: Severity = "warning"
) -> AnomalyEvent:
    summary = "Tráfico de entrada en Gi0/1 por encima de lo normal: 9.0 Mbps frente a 1.0 Mbps"
    anomaly_id = await detector.open(
        NewAnomaly(
            key=KEY,
            kind="above_normal",
            severity=severity,
            score=6.0,
            started_at=at,
            detected_at=at + timedelta(seconds=20),
            summary=summary,
            details={"model": "zscore", "value": 9e6, "expected": 1e6},
        )
    )
    assert anomaly_id is not None
    return AnomalyEvent(
        event="opened",
        anomaly_id=anomaly_id,
        device=KEY.device,
        interface=KEY.interface,
        metric=KEY.metric,
        kind="above_normal",
        severity=severity,
        score=6.0,
        value=9e6,
        expected=1e6,
        started_at=at,
        detected_at=at + timedelta(seconds=20),
        sample_ingested_at=at + timedelta(seconds=19),
        summary=summary,
    )


async def _open(
    alerts: AlertStore, event: AnomalyEvent, rule: Rule = WARNING, *, now: datetime
) -> Outcome:
    return await alerts.apply_opened(event, rule, cooldown_s=COOLDOWN, resolve_hold_s=HOLD, now=now)


async def _close(
    alerts: AlertStore, detector: DetectorStore, event: AnomalyEvent, at: datetime
) -> Outcome:
    await detector.close_anomaly(
        event.anomaly_id, ended_at=at, score=6.0, severity=event.severity, details={}
    )
    return await alerts.apply_closed(
        event.anomaly_id, ended_at=at, resolve_hold_s=HOLD, now=at + timedelta(seconds=1)
    )


async def _one(connection: asyncpg.Connection, sql: str) -> asyncpg.Record:
    row = await connection.fetchrow(sql)
    assert row is not None
    return row


async def _notices(connection: asyncpg.Connection) -> list[tuple[str, str, str]]:
    rows = await connection.fetch("SELECT kind, channel, status FROM notifications ORDER BY id")
    return [(r["kind"], r["channel"], r["status"]) for r in rows]


async def test_fire_once_and_ignore_redelivery(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    event = await _anomaly(detector, T0, "critical")
    first = await _open(alerts, event, CRITICAL, now=T0)
    assert first.action == "fired"
    assert len(first.immediate) == 2
    again = await _open(alerts, event, CRITICAL, now=T0 + timedelta(seconds=5))
    assert again.action == "duplicate"
    assert await _notices(connection) == [
        ("fired", "telegram", "pending"),
        ("fired", "email", "pending"),
    ]
    row = await _one(connection, "SELECT status, title, channels, interface_id FROM alerts")
    assert row["status"] == "firing"
    assert row["title"] == "Tráfico de entrada en Gi0/1 por encima de lo normal"
    assert sorted(row["channels"]) == ["email", "telegram"]
    assert row["interface_id"] is not None


async def test_resolved_notice_waits_and_flapping_stays_silent(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    first = await _anomaly(detector, T0)
    fired = await _open(alerts, first, now=T0)
    for notice in await alerts.claim_new(fired.immediate, now=T0):
        await alerts.mark_sent(notice, at=T0)
    resolved = await _close(alerts, detector, first, T0 + timedelta(minutes=2))
    assert resolved.action == "resolved"
    assert len(resolved.scheduled) == 1
    # Not due yet: the notice waits for the hold.
    assert await alerts.claim_due(now=T0 + timedelta(minutes=3)) == []
    # The link comes back within the hold: the pending "resolved" is dropped, no new notice.
    second = await _anomaly(detector, T0 + timedelta(minutes=4))
    reopened = await _open(alerts, second, now=T0 + timedelta(minutes=4))
    assert reopened.action == "reopened"
    assert reopened.immediate == []
    assert await _notices(connection) == [
        ("fired", "email", "sent"),
        ("resolved", "email", "cancelled"),
    ]
    row = await _one(connection, "SELECT status, occurrences, resolved_at FROM alerts")
    assert (row["status"], row["occurrences"], row["resolved_at"]) == ("firing", 2, None)
    assert await connection.fetchval("SELECT count(*) FROM alerts") == 1


async def test_reopen_after_resolved_was_sent_tells_the_operator(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    first = await _anomaly(detector, T0)
    fired = await _open(alerts, first, now=T0)
    for notice in await alerts.claim_new(fired.immediate, now=T0):
        await alerts.mark_sent(notice, at=T0)
    await _close(alerts, detector, first, T0 + timedelta(minutes=2))
    due = await alerts.claim_due(now=T0 + timedelta(minutes=8))
    assert len(due) == 1
    await alerts.mark_sent(due[0], at=T0 + timedelta(minutes=8))
    second = await _anomaly(detector, T0 + timedelta(minutes=10))
    back = await _open(alerts, second, now=T0 + timedelta(minutes=10))
    assert back.action == "reopened"
    assert len(back.immediate) == 1
    assert (await _notices(connection))[-1] == ("reopened", "email", "pending")


async def test_after_cooldown_a_new_alert_fires(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    first = await _anomaly(detector, T0)
    await _open(alerts, first, now=T0)
    await _close(alerts, detector, first, T0 + timedelta(minutes=2))
    later = T0 + timedelta(minutes=2, seconds=COOLDOWN + 1)
    second = await _anomaly(detector, later)
    outcome = await _open(alerts, second, now=later)
    assert outcome.action == "fired"
    assert await connection.fetchval("SELECT count(*) FROM alerts") == 2


async def test_escalation_notifies_the_new_channels(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    first = await _anomaly(detector, T0, "warning")
    await _open(alerts, first, WARNING, now=T0)
    await _close(alerts, detector, first, T0 + timedelta(minutes=1))
    worse = await _anomaly(detector, T0 + timedelta(minutes=2), "critical")
    outcome = await _open(alerts, worse, CRITICAL, now=T0 + timedelta(minutes=2))
    assert outcome.action == "reopened"
    assert [n for n in await _notices(connection) if n[0] == "escalated"] == [
        ("escalated", "telegram", "pending"),
        ("escalated", "email", "pending"),
    ]
    row = await _one(connection, "SELECT severity, rule, anomaly_id, channels FROM alerts")
    assert (row["severity"], row["rule"], row["anomaly_id"]) == (
        "critical",
        "criticas",
        worse.anomaly_id,
    )
    assert row["channels"] == ["email", "telegram"]


async def test_opened_after_its_anomaly_ended_fires_and_resolves(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    event = await _anomaly(detector, T0)
    await detector.close_anomaly(
        event.anomaly_id, ended_at=T0 + timedelta(minutes=1), score=6.0, severity="warning",
        details={},
    )  # fmt: skip
    outcome = await _open(alerts, event, now=T0 + timedelta(minutes=5))
    assert outcome.action == "fired"
    assert len(outcome.immediate) == 1
    assert len(outcome.scheduled) == 1
    assert await connection.fetchval("SELECT status FROM alerts") == "resolved"
    # The "closed" event arriving afterwards finds nothing open.
    late = await alerts.apply_closed(
        event.anomaly_id, ended_at=T0 + timedelta(minutes=1), resolve_hold_s=HOLD,
        now=T0 + timedelta(minutes=6),
    )  # fmt: skip
    assert late.action == "no_alert"


async def test_sweep_closes_anomalies_whose_closed_event_never_came(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    event = await _anomaly(detector, T0)
    await _open(alerts, event, now=T0)
    assert await detector.close_stale() == 1  # what a detector restart does
    now = datetime.now(tz=UTC)
    assert await alerts.sweep(now=now, grace_s=3600, resolve_hold_s=HOLD) == []
    outcomes = await alerts.sweep(now=now + timedelta(hours=2), grace_s=3600, resolve_hold_s=HOLD)
    assert [o.action for o in outcomes] == ["resolved"]
    assert await connection.fetchval("SELECT status FROM alerts") == "resolved"


async def test_claims_retries_and_no_resend(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    event = await _anomaly(detector, T0, "critical")
    fired = await _open(alerts, event, CRITICAL, now=T0)
    telegram, email = fired.immediate
    assert await alerts.claim_new([telegram, email], now=T0) == [telegram, email]
    assert await alerts.claim_new([telegram, email], now=T0) == []  # claimed once
    delivered = await alerts.mark_sent(telegram, at=T0 + timedelta(seconds=2))
    assert delivered is not None
    assert delivered.channel == "telegram"
    assert delivered.sample_ingested_at == event.sample_ingested_at
    retry_at = T0 + timedelta(seconds=10)
    assert (
        await alerts.mark_failed(email, error="smtp down", max_attempts=2, retry_at=retry_at)
        == "pending"
    )
    assert await alerts.claim_due(now=T0 + timedelta(seconds=5)) == []
    assert await alerts.claim_due(now=retry_at) == [email]
    assert (
        await alerts.mark_failed(email, error="smtp down", max_attempts=2, retry_at=retry_at)
        == "failed"
    )
    # A restart finds nothing left to send: sent and failed rows are never claimed again.
    assert await alerts.claim_due(now=T0 + timedelta(days=1)) == []
    assert await alerts.mark_sent(telegram, at=T0 + timedelta(seconds=30)) is None
    rows = await connection.fetch("SELECT status, attempts, error FROM notifications ORDER BY id")
    assert [(r["status"], r["attempts"], r["error"]) for r in rows] == [
        ("sent", 1, None),
        ("failed", 2, "smtp down"),
    ]


async def test_unclaimed_notice_is_picked_up_after_the_lease(
    alerts: AlertStore, detector: DetectorStore
) -> None:
    event = await _anomaly(detector, T0)
    fired = await _open(alerts, event, now=T0)
    # The process died before claiming: nothing is due until the lease runs out.
    assert await alerts.claim_due(now=T0 + timedelta(seconds=30)) == []
    assert await alerts.claim_due(now=T0 + timedelta(seconds=61)) == fired.immediate


async def test_context_has_series_reference_day_and_syslog(
    alerts: AlertStore, detector: DetectorStore, store: IngestStore
) -> None:
    event = await _anomaly(detector, T0 - timedelta(minutes=5))
    fired = await _open(alerts, event, now=T0)
    await store.write_syslog(
        [
            (
                "test",
                SyslogEvent(
                    ts=T0 - timedelta(minutes=6),
                    received_at=T0 - timedelta(minutes=6),
                    source_ip="10.0.0.1",
                    device="r1",
                    hostname="r1",
                    app="LINK",
                    message="Interface Gi0/1 changed state to down",
                    severity=3,
                    facility=23,
                ),
            )
        ]
    )
    ctx = await alerts.context(fired.immediate[0], now=T0, window_s=3 * 3600)
    assert ctx is not None
    assert ctx.pending
    assert ctx.kind == "fired"
    assert ctx.device == "r1"
    assert ctx.anomaly is not None
    assert ctx.anomaly.interface == "Gi0/1"
    assert ctx.anomaly.value == 9e6
    # Three hours ending now, and the same hours a day earlier, one sample every 10 min.
    assert ctx.today is not None
    assert ctx.today.x.size == 3 * 6
    assert ctx.yesterday is not None
    assert ctx.yesterday.x.size == 3 * 6
    assert ctx.today.t[0] - ctx.yesterday.t[0] == 86_400
    assert [line[2] for line in ctx.syslog] == ["Interface Gi0/1 changed state to down"]
