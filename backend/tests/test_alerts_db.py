"""AlertStore against TimescaleDB: dedup, cooldown, held resolutions, the outbox."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from pydantic import SecretStr

from netsight_backend.alerts.notify import DeliveryError
from netsight_backend.alerts.rules import Channel, Rule, RuleSet
from netsight_backend.alerts.store import AlertStore, Outcome
from netsight_backend.alerts.text import Message
from netsight_backend.detection.describe import Severity
from netsight_backend.detection.store import DetectorStore, NewAnomaly
from netsight_backend.ingest.store import IngestStore
from netsight_backend.settings import AlerterSettings
from netsight_backend.workers import alerter as alerter_module
from netsight_backend.workers.alerter import Alerter
from netsight_backend.workers.detector import Detector
from netsight_common.bus import InMemoryBus
from netsight_common.bus.base import BusError, Delivery
from netsight_common.bus.consumer import ConsumerOptions, StreamConsumer
from netsight_common.schemas import (
    AnomalyEvent,
    MetricBatch,
    Sample,
    SyslogEvent,
    Topic,
    dead_letter_topic,
    encode,
)
from netsight_ml.datasets import SeriesKey
from netsight_ml.online import Transition

T0 = datetime(2026, 12, 20, 12, tzinfo=UTC)
RULES_FILE = Path(__file__).resolve().parents[2] / "deploy" / "alerts" / "rules.yaml"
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
    detector: DetectorStore,
    at: datetime,
    severity: Severity = "warning",
    *,
    key: SeriesKey = KEY,
    kind: str = "above_normal",
) -> AnomalyEvent:
    summary = "Tráfico de entrada en Gi0/1 por encima de lo normal: 9.0 Mbps frente a 1.0 Mbps"
    anomaly_id = await detector.open(
        NewAnomaly(
            key=key,
            kind=kind,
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
        device=key.device,
        interface=key.interface,
        metric=key.metric,
        kind=kind,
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


async def test_opened_after_its_anomaly_ended_is_recorded_silently(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    event = await _anomaly(detector, T0)
    await detector.close_anomaly(
        event.anomaly_id, ended_at=T0 + timedelta(minutes=1), score=6.0, severity="warning",
        details={},
    )  # fmt: skip
    # Catching up after downtime: the anomaly is history, nobody is paged about it.
    outcome = await _open(alerts, event, now=T0 + timedelta(minutes=5))
    assert outcome.action == "fired"
    assert outcome.late
    assert outcome.immediate == []
    assert outcome.scheduled == []
    row = await _one(connection, "SELECT status, channels, resolved_at FROM alerts")
    assert (row["status"], row["channels"]) == ("resolved", [])
    assert row["resolved_at"] == T0 + timedelta(minutes=1)
    assert await connection.fetchval("SELECT count(*) FROM notifications") == 0
    # The "closed" event arriving afterwards finds nothing open.
    late = await alerts.apply_closed(
        event.anomaly_id, ended_at=T0 + timedelta(minutes=1), resolve_hold_s=HOLD,
        now=T0 + timedelta(minutes=6),
    )  # fmt: skip
    assert late.action == "no_alert"


async def test_an_alert_nobody_heard_of_does_not_silence_the_next(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    first = await _anomaly(detector, T0)
    await detector.close_anomaly(
        first.anomaly_id, ended_at=T0 + timedelta(minutes=1), score=6.0, severity="warning",
        details={},
    )  # fmt: skip
    assert (await _open(alerts, first, now=T0 + timedelta(minutes=5))).late
    # Same series, within the cooldown, still going on: the first the operator hears of it.
    second = await _anomaly(detector, T0 + timedelta(minutes=4))
    outcome = await _open(alerts, second, now=T0 + timedelta(minutes=5))
    assert outcome.action == "fired"
    assert await _notices(connection) == [("fired", "email", "pending")]
    # From here on the cooldown works as usual.
    await _close(alerts, detector, second, T0 + timedelta(minutes=6))
    third = await _anomaly(detector, T0 + timedelta(minutes=7))
    again = await _open(alerts, third, now=T0 + timedelta(minutes=7))
    assert (again.action, again.alert_id) == ("reopened", outcome.alert_id)
    assert again.immediate == []


async def test_without_channels_the_cooldown_still_groups(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    off = Rule(name="advertencias", channels=())  # its channels are not configured
    first = await _anomaly(detector, T0)
    await _open(alerts, first, off, now=T0)
    await _close(alerts, detector, first, T0 + timedelta(minutes=1))
    second = await _anomaly(detector, T0 + timedelta(minutes=2))
    again = await _open(alerts, second, off, now=T0 + timedelta(minutes=2))
    assert again.action == "reopened"
    assert await connection.fetchval("SELECT count(*) FROM alerts") == 1


async def test_late_anomaly_does_not_repeat_the_resolved_notice(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    first = await _anomaly(detector, T0)
    fired = await _open(alerts, first, now=T0)
    for notice in await alerts.claim_new(fired.immediate, now=T0):
        await alerts.mark_sent(notice, at=T0)
    await _close(alerts, detector, first, T0 + timedelta(minutes=2))
    for notice in await alerts.claim_due(now=T0 + timedelta(minutes=8)):
        await alerts.mark_sent(notice, at=T0 + timedelta(minutes=8))
    told = [("fired", "email", "sent"), ("resolved", "email", "sent")]
    assert await _notices(connection) == told
    # Came and went within the cooldown, and we only hear of it afterwards.
    blip = await _anomaly(detector, T0 + timedelta(minutes=10))
    await detector.close_anomaly(
        blip.anomaly_id, ended_at=T0 + timedelta(minutes=11), score=6.0, severity="warning",
        details={},
    )  # fmt: skip
    late = await _open(alerts, blip, now=T0 + timedelta(minutes=12))
    assert late.late
    assert late.scheduled == []
    assert await _notices(connection) == told
    row = await _one(connection, "SELECT status, occurrences FROM alerts")
    assert (row["status"], row["occurrences"]) == ("resolved", 2)


LINK = SeriesKey("r1", "Gi0/1", "if_oper_up")


async def test_traffic_of_a_down_link_is_grouped_under_its_alert(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    link = await _anomaly(detector, T0, "critical", key=LINK, kind="link_down")
    fired = await _open(alerts, link, CRITICAL, now=T0)
    assert fired.action == "fired"
    # The same poll drags the interface's traffic down: a symptom, not news.
    traffic = await _anomaly(detector, T0, key=SeriesKey("r1", "Gi0/1", "if_out_bps"))
    grouped = await _open(alerts, traffic, now=T0 + timedelta(seconds=1))
    assert (grouped.action, grouped.alert_id) == ("grouped", fired.alert_id)
    assert grouped.immediate == []
    again = await _open(alerts, traffic, now=T0 + timedelta(seconds=2))
    assert again.action == "duplicate"
    assert await connection.fetchval("SELECT count(*) FROM alerts") == 1
    assert await connection.fetchval("SELECT occurrences FROM alerts") == 2
    assert len(await _notices(connection)) == 2  # only the link's own
    # The link coming back resolves the alert, even while traffic is still recovering;
    # the traffic anomaly closing later changes nothing.
    up = await _close(alerts, detector, link, T0 + timedelta(minutes=2))
    assert up.action == "resolved"
    late = await _close(alerts, detector, traffic, T0 + timedelta(minutes=3))
    assert late.action == "no_alert"
    row = await _one(connection, "SELECT status, resolved_at FROM alerts")
    assert (row["status"], row["resolved_at"]) == ("resolved", T0 + timedelta(minutes=2))


async def test_grouping_needs_the_same_interface_and_a_recent_link_alert(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    link = await _anomaly(detector, T0, "critical", key=LINK, kind="link_down")
    await _open(alerts, link, CRITICAL, now=T0)
    await _close(alerts, detector, link, T0 + timedelta(minutes=1))
    # Within the resolution hold the link is still the likely cause.
    after = await _anomaly(detector, T0 + timedelta(minutes=4))
    held = await _open(alerts, after, now=T0 + timedelta(minutes=5))
    assert held.action == "grouped"
    # Another interface, or the device itself, is a problem of its own.
    other = await _anomaly(detector, T0, key=SeriesKey("r1", "Gi0/2", "if_in_bps"))
    assert (await _open(alerts, other, now=T0 + timedelta(minutes=5))).action == "fired"
    cpu = await _anomaly(detector, T0, key=SeriesKey("r1", None, "cpu_pct"))
    assert (await _open(alerts, cpu, now=T0 + timedelta(minutes=5))).action == "fired"
    # Past the hold, traffic trouble on the interface alerts again.
    later = await _anomaly(
        detector, T0 + timedelta(minutes=10), key=SeriesKey("r1", "Gi0/1", "if_out_bps")
    )
    assert (await _open(alerts, later, now=T0 + timedelta(minutes=10))).action == "fired"
    assert await connection.fetchval("SELECT count(*) FROM alerts") == 4


@pytest.mark.parametrize("metric", ["if_in_errors_ps", "if_out_discards_ps"])
async def test_errors_on_a_down_link_still_alert(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection, metric: str
) -> None:
    """Errors do not follow from a link being down: a burst can be a bad cable or optic."""
    link = await _anomaly(detector, T0, "critical", key=LINK, kind="link_down")
    fired = await _open(alerts, link, CRITICAL, now=T0)
    key = SeriesKey("r1", "Gi0/1", metric)
    while_down = await _open(alerts, await _anomaly(detector, T0, key=key), now=T0)
    assert while_down.action == "fired"
    assert while_down.alert_id != fired.alert_id
    assert len(while_down.immediate) == 1
    assert (
        await connection.fetchval("SELECT occurrences FROM alerts WHERE id = $1", fired.alert_id)
        == 1
    )


async def test_errors_as_the_link_returns_still_alert(
    alerts: AlertStore, detector: DetectorStore
) -> None:
    link = await _anomaly(detector, T0, "critical", key=LINK, kind="link_down")
    await _open(alerts, link, CRITICAL, now=T0)
    await _close(alerts, detector, link, T0 + timedelta(minutes=2))
    back = T0 + timedelta(minutes=3)  # within the hold, when traffic is still grouped
    errors = await _anomaly(detector, back, key=SeriesKey("r1", "Gi0/1", "if_in_errors_ps"))
    outcome = await _open(alerts, errors, now=back)
    assert outcome.action == "fired"
    assert len(outcome.immediate) == 1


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


# ----------------------------------------------------------------------------- the worker
class FakeChannel:
    def __init__(self, channel: Channel, error: DeliveryError | None = None) -> None:
        self.channel = channel
        self.error = error
        self.sent: list[tuple[Message, bytes | None, str]] = []

    async def send(self, message: Message, chart: bytes | None, *, key: str) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append((message, chart, key))

    async def aclose(self) -> None:
        return None


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _worker(alerts: AlertStore, clock: Clock, **channels: FakeChannel) -> Alerter:
    return Alerter(
        alerts,
        RuleSet.load(RULES_FILE),
        dict(channels),
        tz=ZoneInfo("America/Mexico_City"),
        dashboard_url="http://panel.test",
        clock=clock,
    )


def _delivery(event: AnomalyEvent, n: int = 1) -> Delivery:
    return Delivery(f"{n}-0", "anomalies.v1", encode(event), 1, 0)


async def _drain(worker: Alerter) -> list[str]:
    results = []
    while not worker.queue.empty():
        results.append(await worker.deliver(worker.queue.get_nowait()))
    return results


async def test_worker_fires_renders_and_records_delivery(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    clock = Clock(T0)
    telegram, email = FakeChannel("telegram"), FakeChannel("email")
    worker = _worker(alerts, clock, telegram=telegram, email=email)
    event = await _anomaly(detector, T0 - timedelta(minutes=2), "critical")
    assert await worker.handle([_delivery(event)]) == []
    assert worker.queue.qsize() == 2
    assert await _drain(worker) == ["sent", "sent"]
    message, chart, key = telegram.sent[0]
    assert message.subject.startswith("[NetSight] 🔴 CRÍTICA · Tráfico de entrada en Gi0/1")
    assert "http://panel.test/devices/r1" in message.text
    assert chart is not None
    assert chart.startswith(b"\x89PNG")
    assert key.startswith("netsight-notice-")
    assert len(email.sent) == 1
    rows = await connection.fetch("SELECT status, notified_at FROM notifications")
    assert {r["status"] for r in rows} == {"sent"}
    assert all(r["notified_at"] == T0 for r in rows)

    # The anomaly ends: a text-only "resolved" notice goes out once the hold is over.
    await detector.close_anomaly(
        event.anomaly_id, ended_at=T0, score=6.0, severity="critical", details={}
    )
    closed = event.model_copy(update={"event": "closed", "ended_at": T0})
    await worker.handle([_delivery(closed, 2)])
    assert worker.queue.empty()
    clock.now = T0 + timedelta(minutes=6)
    await worker.enqueue(await alerts.claim_due(now=clock.now))
    assert await _drain(worker) == ["sent", "sent"]
    resolved, chart, _ = telegram.sent[1]
    assert resolved.subject.startswith("[NetSight] ✅ Resuelta · ")
    assert chart is None


async def test_worker_retries_then_gives_up(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    clock = Clock(T0)
    email = FakeChannel("email", DeliveryError("smtp: down"))
    worker = _worker(alerts, clock, email=email)
    worker._max_attempts = 2
    event = await _anomaly(detector, T0 - timedelta(minutes=2), "warning")
    await worker.handle([_delivery(event)])
    assert await _drain(worker) == ["retry"]
    row = await _one(
        connection, "SELECT status, attempts, error, next_attempt_at FROM notifications"
    )
    assert (row["status"], row["attempts"], row["error"]) == ("pending", 1, "smtp: down")
    assert T0 + timedelta(seconds=4) <= row["next_attempt_at"] <= T0 + timedelta(seconds=6)
    clock.now = T0 + timedelta(seconds=10)
    await worker.enqueue(await alerts.claim_due(now=clock.now))
    assert await _drain(worker) == ["failed"]
    assert await connection.fetchval("SELECT status FROM notifications") == "failed"


async def test_permanent_errors_are_not_retried(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    clock = Clock(T0)
    telegram = FakeChannel("telegram", DeliveryError("telegram 401: Unauthorized", permanent=True))
    worker = _worker(alerts, clock, telegram=telegram, email=FakeChannel("email"))
    event = await _anomaly(detector, T0 - timedelta(minutes=2), "critical")
    await worker.handle([_delivery(event)])
    assert sorted(await _drain(worker)) == ["failed", "sent"]
    rows = await connection.fetch(
        "SELECT channel, status, attempts FROM notifications ORDER BY channel"
    )
    assert [(r["channel"], r["status"], r["attempts"]) for r in rows] == [
        ("email", "sent", 1),
        ("telegram", "failed", 1),
    ]


async def test_unconfigured_channels_and_silenced_kinds(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    clock = Clock(T0)
    worker = _worker(alerts, clock, email=FakeChannel("email"))  # no Telegram configured
    event = await _anomaly(detector, T0 - timedelta(minutes=2), "critical")
    await worker.handle([_delivery(event)])
    assert await connection.fetchval("SELECT channels FROM alerts") == ["email"]
    assert await connection.fetchval("SELECT array_agg(channel) FROM notifications") == ["email"]
    # Lower RTT than usual is good news: no alert at all.
    better = event.model_copy(
        update={"anomaly_id": event.anomaly_id + 1000, "metric": "probe_rtt_ms",
                "kind": "below_normal", "interface": None}
    )  # fmt: skip
    outcome = await worker.apply(better)
    assert outcome.action == "no_alert"
    assert await connection.fetchval("SELECT count(*) FROM alerts") == 1


async def test_invalid_events_are_dead_lettered(alerts: AlertStore) -> None:
    worker = _worker(alerts, Clock(T0))
    bad = Delivery("1-0", "anomalies.v1", b'{"event": "opened"}', 1, 0)
    rejected = await worker.handle([bad])
    assert len(rejected) == 1
    assert rejected[0].reason.startswith("invalid AnomalyEvent")


def test_retry_delay_backs_off_and_honours_retry_after(alerts: AlertStore) -> None:
    worker = _worker(alerts, Clock(T0))
    assert 4.0 <= worker.retry_delay(1) <= 6.0
    assert 16.0 <= worker.retry_delay(3) <= 24.0
    assert worker.retry_delay(30) <= 600 * 1.2
    assert worker.retry_delay(1, retry_after_s=42.0) == 42.0


@pytest.mark.usefixtures("alerts")  # the device and its series
async def test_run_consumes_delivers_sweeps_and_stops(
    database_url: str,
    detector: DetectorStore,
    connection: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole worker: consumer, delivery workers, due and sweep loops, clean stop."""
    bus = InMemoryBus()
    telegram, email = FakeChannel("telegram"), FakeChannel("email")
    monkeypatch.setattr(alerter_module, "create_bus", lambda _url: bus)
    monkeypatch.setattr(
        alerter_module, "build_notifiers", lambda _settings: {"telegram": telegram, "email": email}
    )
    settings = AlerterSettings(
        database_url=SecretStr(database_url),
        db_connect_timeout_s=10,
        db_pool_size=2,
        bus_url="memory://",
        rules_path=RULES_FILE,
        delivery_workers=2,
        due_poll_s=0.05,
        sweep_interval_s=0.05,
        sweep_grace_s=0,
    )
    stop = asyncio.Event()
    task = asyncio.create_task(alerter_module.run(settings, stop))
    now = datetime.now(UTC)
    event = await _anomaly(detector, now - timedelta(seconds=30), "critical")
    try:
        # The group is created at the end of the stream once the consumer starts: keep
        # publishing (redelivery is harmless) until both channels have the notice.
        for _ in range(200):
            await bus.publish(Topic.ANOMALIES, encode(event))
            await asyncio.sleep(0.05)
            if telegram.sent and email.sent:
                break
        assert len(telegram.sent) == len(email.sent) == 1
        # Its "closed" event never comes: the sweep resolves the alert.
        await detector.close_anomaly(
            event.anomaly_id, ended_at=now - timedelta(seconds=5), score=6.0,
            severity="critical", details={},
        )  # fmt: skip
        for _ in range(200):
            if await connection.fetchval("SELECT status FROM alerts") == "resolved":
                break
            await asyncio.sleep(0.05)
        assert await connection.fetchval("SELECT status FROM alerts") == "resolved"
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=10)
    assert (
        await connection.fetchval("SELECT count(*) FROM notifications WHERE status = 'sent'") == 2
    )


# ------------------------------------------------------- anomalies whose event was lost
class BrokenBus(InMemoryBus):
    """Refuses every write while ``down``, like a Redis that is full or gone."""

    down = True

    async def publish_many(self, topic: str, payloads: Sequence[bytes]) -> list[str]:
        if self.down:
            raise BusError("OOM command not allowed when used memory > 'maxmemory'")
        return await super().publish_many(topic, payloads)


def _detector_worker(store: DetectorStore, bus: InMemoryBus, clock: Clock) -> Detector:
    def epoch() -> float:
        return clock.now.timestamp()

    scorer: Any = SimpleNamespace(model="zscore", threshold=3.6)
    return Detector(scorer, store, bus, clock=epoch)


async def _transition(
    worker: Detector, kind: Any, at: datetime, *, opened_at: datetime, key: SeriesKey = LINK
) -> None:
    """What the detector does when its scorer opens or closes an anomaly."""
    tr = Transition(
        key, kind, at=at.timestamp(), opened_at=opened_at.timestamp(), value=0.0, expected=1.0,
        rarity=6.0, peak=6.0,
    )  # fmt: skip
    await worker._apply(tr, Delivery("1-0", "metrics.v1", b"", 1, int(at.timestamp() * 1000)))


GRACE, MAX_AGE = 15.0, 3600.0


async def _recover(worker: Alerter) -> int:
    return await worker.recover_missed(grace_s=GRACE, max_age_s=MAX_AGE)


async def test_lost_event_is_recovered_once_and_a_late_one_is_ignored(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    clock = Clock(T0)
    email = FakeChannel("email")
    worker = _worker(alerts, clock, email=email)
    event = await _anomaly(detector, T0 - timedelta(seconds=20))  # detected at T0
    # Its event may still be on the way.
    clock.now = T0 + timedelta(seconds=GRACE - 1)
    assert await _recover(worker) == 0
    clock.now = T0 + timedelta(seconds=GRACE + 1)
    assert await _recover(worker) == 1
    assert await _drain(worker) == ["sent"]
    # The latency of a recovered alert is counted too, from the detection.
    row = await _one(connection, "SELECT sample_ingested_at, notified_at FROM notifications")
    assert row["notified_at"] - row["sample_ingested_at"] == timedelta(seconds=GRACE + 1)
    assert await _recover(worker) == 0
    await worker.handle([_delivery(event)])
    assert worker.queue.empty()
    assert await connection.fetchval("SELECT occurrences FROM alerts") == 1
    # From here on it is an alert like any other: its "closed" event resolves it.
    closed = event.model_copy(update={"event": "closed", "ended_at": clock.now})
    await worker.handle([_delivery(closed, 2)])
    assert await connection.fetchval("SELECT status FROM alerts") == "resolved"


async def test_dead_lettered_event_is_recovered_when_the_database_returns(
    alerts: AlertStore,
    detector: DetectorStore,
    connection: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock(T0)
    worker = _worker(alerts, clock, email=FakeChannel("email"))
    event = await _anomaly(detector, T0 - timedelta(seconds=20))  # detected at T0
    bus = InMemoryBus()
    await bus.publish(Topic.ANOMALIES, encode(event))

    async def down(*_args: Any, **_kwargs: Any) -> Outcome:
        raise ConnectionRefusedError("database down")

    consumer = StreamConsumer(
        bus, topic=Topic.ANOMALIES, group="alerter", consumer="a", handler=worker.handle,
        options=ConsumerOptions(
            block_ms=1, claim_idle_ms=0, claim_interval_s=0, retry_backoff_s=0.001,
        ),
    )  # fmt: skip
    stop = asyncio.Event()
    with monkeypatch.context() as patch:
        patch.setattr(alerts, "apply_opened", down)
        task = asyncio.create_task(consumer.run(stop))
        for _ in range(500):
            if bus.messages(dead_letter_topic(Topic.ANOMALIES)):
                break
            await asyncio.sleep(0.01)
        stop.set()
        await asyncio.wait_for(task, timeout=5)
    # Given up on: the event is not coming back, and nothing reads the dead letters.
    assert len(bus.messages(dead_letter_topic(Topic.ANOMALIES))) == 1
    assert bus.pending_count(Topic.ANOMALIES, "alerter") == 0
    assert await connection.fetchval("SELECT count(*) FROM alerts") == 0
    clock.now = T0 + timedelta(minutes=59)
    assert await _recover(worker) == 1
    assert await _drain(worker) == ["sent"]


async def test_starting_after_a_long_stop_does_not_send_old_news(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    clock = Clock(T0)
    email = FakeChannel("email")
    worker = _worker(alerts, clock, email=email)

    def errors(n: int) -> SeriesKey:
        return SeriesKey("r1", f"Gi0/{n}", "if_in_errors_ps")

    # Older than the window, still open: only in the dashboard.
    await _anomaly(detector, T0 - timedelta(hours=2), key=errors(1))
    # Recent but over: in the history, nobody is told.
    over = await _anomaly(detector, T0 - timedelta(minutes=50), key=errors(2))
    await detector.close_anomaly(
        over.anomaly_id, ended_at=T0 - timedelta(minutes=40), score=6.0, severity="warning",
        details={},
    )  # fmt: skip
    # Recent and still going on: the one the operator needs.
    current = await _anomaly(detector, T0 - timedelta(minutes=30), key=errors(3))
    assert await _recover(worker) == 2
    assert await _drain(worker) == ["sent"]
    rows = await connection.fetch("SELECT anomaly_id, status, channels FROM alerts ORDER BY id")
    assert [(r["anomaly_id"], r["status"], r["channels"]) for r in rows] == [
        (over.anomaly_id, "resolved", []),
        (current.anomaly_id, "firing", ["email"]),
    ]


async def test_recovery_follows_the_rules_and_the_cooldown(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    clock = Clock(T0)
    email = FakeChannel("email")
    worker = _worker(alerts, clock, email=email)
    # Lower RTT than usual: the rules drop it, on every sweep.
    rtt = SeriesKey("r1", None, "probe_rtt_ms")
    await _anomaly(detector, T0 - timedelta(minutes=5), key=rtt, kind="below_normal")
    # Seeded faults are not detections.
    await connection.execute(
        "INSERT INTO anomalies (device_id, metric, source, severity, started_at, detected_at) "
        "SELECT id, 'cpu_pct', 'ground_truth', 'critical', $1, $1 FROM devices",
        T0 - timedelta(minutes=5),
    )
    assert await _recover(worker) == 0
    assert await _recover(worker) == 0
    assert await connection.fetchval("SELECT count(*) FROM alerts") == 0
    # A lost reopening folds into the alert that just resolved, without a new notice.
    first = await _anomaly(detector, T0 - timedelta(minutes=5))
    await worker.handle([_delivery(first)])
    assert await _drain(worker) == ["sent"]
    await _close(alerts, detector, first, T0 - timedelta(minutes=3))
    await _anomaly(detector, T0 - timedelta(minutes=1))
    assert await _recover(worker) == 1
    assert worker.queue.empty()
    row = await _one(connection, "SELECT status, occurrences FROM alerts")
    assert (row["status"], row["occurrences"]) == ("firing", 2)
    assert await _notices(connection) == [
        ("fired", "email", "sent"),
        ("resolved", "email", "cancelled"),
    ]


async def test_recovery_keeps_the_traffic_of_a_down_link_under_its_alert(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    """The bus refused the whole poll: the link was stored first and is recovered first."""
    clock = Clock(T0)
    bus = BrokenBus()
    source = _detector_worker(detector, bus, clock)
    await _transition(source, "open", T0, opened_at=T0)
    out = SeriesKey("r1", "Gi0/1", "if_out_bps")
    await _transition(source, "open", T0, opened_at=T0, key=out)
    clock.now = T0 + timedelta(seconds=GRACE + 1)
    worker = _worker(alerts, clock, email=FakeChannel("email"))
    assert await _recover(worker) == 2
    assert await _drain(worker) == ["sent"]
    row = await _one(connection, "SELECT metric, occurrences FROM alerts")
    assert (row["metric"], row["occurrences"]) == ("if_oper_up", 2)
    # The detector's "closed" event is lost as well: the older half of the sweep resolves it.
    await _transition(source, "close", T0 + timedelta(minutes=2), opened_at=T0)
    assert bus.messages(Topic.ANOMALIES) == []
    outcomes = await alerts.sweep(now=T0 + timedelta(minutes=5), grace_s=120, resolve_hold_s=HOLD)
    assert [o.action for o in outcomes] == ["resolved"]


async def test_event_and_sweep_at_the_same_time_raise_one_alert(
    alerts: AlertStore, detector: DetectorStore, connection: asyncpg.Connection
) -> None:
    clock = Clock(T0)
    worker = _worker(alerts, clock, email=FakeChannel("email"))
    events = []
    for metric in ("if_in_bps", "if_out_bps", "if_in_errors_ps", "cpu_pct", "mem_used_pct"):
        key = SeriesKey("r1", "Gi0/1" if metric.startswith("if_") else None, metric)
        await _anomaly(detector, T0 - timedelta(minutes=2), key=key)  # its event was lost
        events.append(await _anomaly(detector, T0 - timedelta(minutes=1), key=key))  # arrives now
    deliveries = [_delivery(event, n) for n, event in enumerate(events, 1)]
    await asyncio.gather(_recover(worker), worker.handle(deliveries))
    rows = await connection.fetch("SELECT occurrences FROM alerts")
    assert [r["occurrences"] for r in rows] == [2] * len(events)
    assert await _drain(worker) == ["sent"] * len(events)


@pytest.mark.usefixtures("alerts")  # the device and its series
async def test_run_alerts_an_anomaly_whose_event_was_never_published(
    database_url: str,
    detector: DetectorStore,
    connection: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The detector stores the anomaly, the bus refuses its event: the alert still goes out,
    once, even if the event turns up afterwards."""
    bus = BrokenBus()
    telegram, email = FakeChannel("telegram"), FakeChannel("email")
    monkeypatch.setattr(alerter_module, "create_bus", lambda _url: bus)
    monkeypatch.setattr(
        alerter_module, "build_notifiers", lambda _settings: {"telegram": telegram, "email": email}
    )
    settings = AlerterSettings(
        database_url=SecretStr(database_url),
        db_connect_timeout_s=10,
        db_pool_size=2,
        bus_url="memory://",
        rules_path=RULES_FILE,
        due_poll_s=0.05,
        sweep_interval_s=0.05,
        recover_grace_s=0,
    )
    clock = Clock(datetime.now(UTC))
    await _transition(
        _detector_worker(detector, bus, clock), "open", clock.now, opened_at=clock.now
    )
    assert bus.messages(Topic.ANOMALIES) == []
    stored = await _one(connection, "SELECT * FROM anomalies")
    assert stored["ended_at"] is None

    stop = asyncio.Event()
    task = asyncio.create_task(alerter_module.run(settings, stop))
    try:
        for _ in range(100):
            if telegram.sent and email.sent:
                break
            await asyncio.sleep(0.05)
        assert len(telegram.sent) == len(email.sent) == 1, "the anomaly never raised an alert"
        assert telegram.sent[0][0].subject.startswith("[NetSight] 🔴 CRÍTICA · Enlace Gi0/1 caído")
        bus.down = False
        event = AnomalyEvent(
            event="opened", anomaly_id=stored["id"], device="r1", interface="Gi0/1",
            metric="if_oper_up", kind="link_state", severity="critical", score=6.0, value=0.0,
            expected=1.0, started_at=clock.now, detected_at=clock.now,
            sample_ingested_at=clock.now, summary=stored["summary"],
        )  # fmt: skip
        await bus.publish(Topic.ANOMALIES, encode(event))
        for _ in range(100):
            if await bus.group_lag(Topic.ANOMALIES, alerter_module.GROUP) == 0:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=10)
    assert len(telegram.sent) == len(email.sent) == 1
    row = await _one(connection, "SELECT count(*) AS alerts, max(occurrences) AS n FROM alerts")
    assert (row["alerts"], row["n"]) == (1, 1)
