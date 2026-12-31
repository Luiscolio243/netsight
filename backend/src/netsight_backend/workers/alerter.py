"""Alerter worker: anomaly events in, deduplicated alerts and notices out (ADR-0014).

Consumes ``anomalies.v1`` in its own group. Each event changes alert state in one
transaction that also writes the notices it owes (the outbox); after commit the notices
are claimed and handed to delivery workers, which render the text and chart, send, and
record the result. A loop picks up retries, held "resolved" notices and anything a
crash left behind. Another, the sweep, makes up for lost events from the ``anomalies``
table: it alerts recent anomalies whose "opened" event never came and closes alerts whose
anomaly ended without a "closed" event.

Delivery is at least once: a notice is recorded as sent only after the channel accepted
it, so a crash between the two can repeat it (the email Message-ID stays the same).
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import structlog
from prometheus_client import Counter, Gauge, Histogram
from pydantic import ValidationError

from netsight_backend.alerts.chart import render_chart
from netsight_backend.alerts.notify import (
    DeliveryError,
    EmailNotifier,
    Notifier,
    TelegramNotifier,
)
from netsight_backend.alerts.rules import RuleSet
from netsight_backend.alerts.store import AlertStore, Outcome
from netsight_backend.alerts.text import render
from netsight_backend.db.migrate import wait_for_database
from netsight_backend.settings import AlerterSettings
from netsight_common.bus import create_bus
from netsight_common.bus.base import Delivery
from netsight_common.bus.consumer import ConsumerOptions, Rejected, StreamConsumer
from netsight_common.logs import configure_logging
from netsight_common.observability import start_metrics_server
from netsight_common.runtime import install_signal_handlers
from netsight_common.schemas import AnomalyEvent, Topic, decode

log = structlog.get_logger("netsight.alerter")

GROUP = "alerter"

ALERT_LATENCY = Histogram(
    "netsight_alert_latency_seconds",
    "Bus entry of the sample that opened the anomaly to the channel accepting the notice",
    ["channel"],
    buckets=(0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 7.5, 10.0, 20.0, 30.0, 60.0),
)
SEND_SECONDS = Histogram(
    "netsight_alert_send_seconds",
    "Rendering and sending one notice",
    ["channel"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0),
)
NOTICES = Counter(
    "netsight_alert_notices_total", "Notice delivery attempts", ["channel", "kind", "result"]
)
TRANSITIONS = Counter("netsight_alert_transitions_total", "Alert state changes", ["action"])
RECOVERED = Counter(
    "netsight_alert_recovered_anomalies_total",
    "Anomalies whose event was lost, picked up from the database",
)
QUEUED = Gauge("netsight_alert_delivery_queue", "Notices waiting for a delivery worker")


def _utc_now() -> datetime:
    return datetime.now(tz=UTC)


class Alerter:
    def __init__(
        self,
        store: AlertStore,
        rules: RuleSet,
        notifiers: dict[str, Notifier],
        *,
        tz: ZoneInfo,
        dashboard_url: str,
        chart_window_s: float = 3 * 3600.0,
        max_attempts: int = 6,
        retry_base_s: float = 5.0,
        retry_max_s: float = 600.0,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._store = store
        self._rules = rules
        self._notifiers = notifiers
        self._tz = tz
        self._dashboard_url = dashboard_url
        self._window_s = chart_window_s
        self._max_attempts = max_attempts
        self._retry_base_s = retry_base_s
        self._retry_max_s = retry_max_s
        self._clock = clock
        self._applying = asyncio.Lock()
        self.queue: asyncio.Queue[int] = asyncio.Queue()

    # -- events ---------------------------------------------------------------------------
    async def handle(self, deliveries: Sequence[Delivery]) -> list[Rejected]:
        """Apply anomaly events in order. Database errors propagate: the batch is not
        acknowledged and comes back, and every step is idempotent."""
        rejected: list[Rejected] = []
        for delivery in deliveries:
            try:
                event = decode(AnomalyEvent, delivery.payload)
            except ValidationError as exc:
                rejected.append(Rejected(delivery, f"invalid AnomalyEvent: {exc}"))
                continue
            await self._follow_up(event, await self.apply(event))
        return rejected

    async def recover_missed(self, *, grace_s: float, max_age_s: float) -> int:
        """Alert anomalies that are in the database but whose "opened" event never came:
        the bus refused it, or it was dead-lettered while the database was down. They go
        through the same rules, deduplication and cooldown as an event, and one that has
        already ended is recorded without telling anyone. Returns how many it picked up."""
        now = self._clock()
        events = await self._store.missed(
            since=now - timedelta(seconds=max_age_s), until=now - timedelta(seconds=grace_s)
        )
        recovered = 0
        for event in events:
            outcome = await self.apply(event)
            if outcome.action in {"no_alert", "duplicate"}:
                continue  # dropped by a rule (seen again on every sweep), or it just arrived
            recovered += 1
            RECOVERED.inc()
            await self._follow_up(event, outcome, recovered=True)
        return recovered

    async def _follow_up(
        self, event: AnomalyEvent, outcome: Outcome, *, recovered: bool = False
    ) -> None:
        """Count and log a state change, and hand its notices to the delivery workers."""
        TRANSITIONS.labels(outcome.action).inc()
        if outcome.action != "no_alert" or event.event == "opened":
            log.info(
                "alert_" + outcome.action,
                anomaly_id=event.anomaly_id,
                alert_id=outcome.alert_id,
                series=f"{event.device}/{event.interface or '-'}/{event.metric}",
                severity=event.severity,
                notices=len(outcome.immediate),
                late=outcome.late,
                recovered=recovered,
            )
        await self.enqueue(await self._store.claim_new(outcome.immediate, now=self._clock()))

    async def apply(self, event: AnomalyEvent) -> Outcome:
        # The consumer and the sweep both get here. Two anomalies of one series at the same
        # time would both find no alert and fire one each: the unique index stops the
        # second, but only by failing its batch, which then waits for its redelivery.
        async with self._applying:
            return await self._apply(event)

    async def _apply(self, event: AnomalyEvent) -> Outcome:
        defaults = self._rules.defaults
        if event.event == "closed":
            return await self._store.apply_closed(
                event.anomaly_id,
                ended_at=event.ended_at or event.detected_at,
                resolve_hold_s=defaults.resolve_hold_s,
                now=self._clock(),
            )
        rule = self._rules.first_match(event)
        if rule is None or not rule.channels:
            return Outcome("no_alert")
        # Channels the rule wants but that are not configured are left out: the alert is
        # still recorded and shown, just not sent there.
        enabled = tuple(c for c in rule.channels if c in self._notifiers)
        return await self._store.apply_opened(
            event,
            rule.model_copy(update={"channels": enabled}),
            cooldown_s=self._rules.cooldown_s(rule),
            resolve_hold_s=defaults.resolve_hold_s,
            now=self._clock(),
        )

    async def enqueue(self, ids: Sequence[int]) -> None:
        for notification_id in ids:
            self.queue.put_nowait(notification_id)
        QUEUED.set(self.queue.qsize())

    # -- delivery -------------------------------------------------------------------------
    def retry_delay(self, attempts: int, retry_after_s: float | None = None) -> float:
        """Exponential backoff with jitter; never sooner than the channel asked."""
        delay = min(self._retry_max_s, self._retry_base_s * 2 ** max(0, attempts - 1))
        delay *= random.uniform(0.8, 1.2)  # noqa: S311 - jitter, not security
        return max(delay, retry_after_s or 0.0)

    async def deliver(self, notification_id: int) -> str:
        """Send one claimed notice; returns what happened (for logs and tests)."""
        started = time.perf_counter()
        ctx = await self._store.context(notification_id, now=self._clock(), window_s=self._window_s)
        if ctx is None or not ctx.pending:
            return "skipped"  # cancelled (the alert reopened) or gone
        notifier = self._notifiers.get(ctx.channel)
        if notifier is None:
            await self._store.mark_failed(
                notification_id,
                error=f"channel {ctx.channel} is not configured",
                max_attempts=0,
                retry_at=self._clock(),
            )
            NOTICES.labels(ctx.channel, ctx.kind, "failed").inc()
            return "failed"
        message = render(ctx, tz=self._tz, dashboard_url=self._dashboard_url, now=self._clock())
        chart = None
        if ctx.kind != "resolved":
            chart = await asyncio.to_thread(render_chart, ctx, self._tz)
        try:
            await notifier.send(message, chart, key=f"netsight-notice-{notification_id}")
        except DeliveryError as exc:
            return await self._failed(ctx.channel, ctx.kind, notification_id, ctx.attempts, exc)
        except Exception as exc:  # a bug in a channel must not stop the others
            log.exception("notice_send_crashed", notification_id=notification_id)
            return await self._failed(
                ctx.channel, ctx.kind, notification_id, ctx.attempts, DeliveryError(repr(exc))
            )
        sent_at = self._clock()
        delivered = await self._store.mark_sent(notification_id, at=sent_at)
        SEND_SECONDS.labels(ctx.channel).observe(time.perf_counter() - started)
        NOTICES.labels(ctx.channel, ctx.kind, "sent").inc()
        latency = None
        if delivered is not None and delivered.sample_ingested_at is not None:
            latency = (sent_at - delivered.sample_ingested_at).total_seconds()
            ALERT_LATENCY.labels(ctx.channel).observe(max(0.0, latency))
        log.info(
            "notice_sent",
            notification_id=notification_id,
            alert_id=ctx.alert_id,
            channel=ctx.channel,
            kind=ctx.kind,
            attempt=ctx.attempts,
            latency_s=None if latency is None else round(latency, 3),
        )
        return "sent"

    async def _failed(
        self, channel: str, kind: str, notification_id: int, attempts: int, exc: DeliveryError
    ) -> str:
        delay = self.retry_delay(attempts, exc.retry_after_s)
        status = await self._store.mark_failed(
            notification_id,
            error=str(exc),
            max_attempts=attempts if exc.permanent else self._max_attempts,
            retry_at=self._clock() + timedelta(seconds=delay),
        )
        result = "failed" if status == "failed" else "retry"
        NOTICES.labels(channel, kind, result).inc()
        log.warning(
            "notice_failed",
            notification_id=notification_id,
            channel=channel,
            attempt=attempts,
            error=str(exc),
            gives_up=result == "failed",
            retry_in_s=None if result == "failed" else round(delay, 1),
        )
        return result

    async def delivery_worker(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                notification_id = await asyncio.wait_for(self.queue.get(), timeout=1.0)
            except TimeoutError:
                continue
            QUEUED.set(self.queue.qsize())
            try:
                await self.deliver(notification_id)
            except Exception:  # database trouble: the lease expires and it is retried
                log.exception("notice_delivery_crashed", notification_id=notification_id)

    async def due_loop(self, stop: asyncio.Event, *, poll_s: float) -> None:
        while not await _wait(stop, poll_s):
            try:
                await self.enqueue(await self._store.claim_due(now=self._clock()))
            except Exception:
                log.exception("claim_due_failed")

    async def sweep_loop(
        self,
        stop: asyncio.Event,
        *,
        interval_s: float,
        grace_s: float,
        recover_grace_s: float,
        recover_max_age_s: float,
    ) -> None:
        while not await _wait(stop, interval_s):
            try:
                await self.recover_missed(grace_s=recover_grace_s, max_age_s=recover_max_age_s)
            except Exception:
                log.exception("recover_missed_failed")
            try:
                outcomes = await self._store.sweep(
                    now=self._clock(),
                    grace_s=grace_s,
                    resolve_hold_s=self._rules.defaults.resolve_hold_s,
                )
            except Exception:
                log.exception("sweep_failed")
                continue
            for outcome in outcomes:
                TRANSITIONS.labels(outcome.action).inc()
                log.info("alert_swept", alert_id=outcome.alert_id, action=outcome.action)


async def _wait(stop: asyncio.Event, seconds: float) -> bool:
    """Sleep up to ``seconds``; ``True`` if ``stop`` was set meanwhile."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        return False
    return True


def build_notifiers(settings: AlerterSettings) -> dict[str, Notifier]:
    notifiers: dict[str, Notifier] = {}
    token = settings.telegram_bot_token
    if token is not None and settings.telegram_chat_id:
        notifiers["telegram"] = TelegramNotifier(
            token.get_secret_value(),
            settings.telegram_chat_id,
            api_base=settings.telegram_api_base,
        )
    if settings.smtp_host and settings.email_recipients:
        password = settings.smtp_password
        notifiers["email"] = EmailNotifier(
            host=settings.smtp_host,
            port=settings.smtp_port,
            sender=settings.email_from,
            recipients=settings.email_recipients,
            username=settings.smtp_username,
            password=None if password is None else password.get_secret_value(),
            start_tls=settings.smtp_starttls,
            use_tls=settings.smtp_tls,
        )
    return notifiers


async def run(settings: AlerterSettings, stop: asyncio.Event) -> None:
    rules = RuleSet.load(settings.rules_path)
    notifiers = build_notifiers(settings)
    log.info(
        "alerter_configured",
        rules=[r.name for r in rules.rules],
        channels=sorted(notifiers),
        telegram_api=settings.telegram_api_base if "telegram" in notifiers else None,
        smtp=f"{settings.smtp_host}:{settings.smtp_port}" if "email" in notifiers else None,
    )
    await wait_for_database(settings.asyncpg_dsn(), settings.db_connect_timeout_s)
    store = await AlertStore.connect(settings.asyncpg_dsn(), pool_size=settings.db_pool_size)
    bus = create_bus(settings.bus_url)
    alerter = Alerter(
        store,
        rules,
        notifiers,
        tz=ZoneInfo(settings.display_timezone),
        dashboard_url=settings.dashboard_url,
        chart_window_s=settings.chart_window_s,
        max_attempts=settings.max_attempts,
        retry_base_s=settings.retry_base_s,
        retry_max_s=settings.retry_max_s,
    )
    consumer = StreamConsumer(
        bus,
        topic=Topic.ANOMALIES,
        group=GROUP,
        consumer=settings.consumer_name,
        handler=alerter.handle,
        # A new group starts at the end of the stream: a first start must not page anyone
        # about the history. After that the group resumes where it left off.
        options=ConsumerOptions(batch_size=settings.batch_size, from_latest=True),
    )
    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(consumer.run(stop))
            tasks.create_task(alerter.due_loop(stop, poll_s=settings.due_poll_s))
            tasks.create_task(
                alerter.sweep_loop(
                    stop,
                    interval_s=settings.sweep_interval_s,
                    grace_s=settings.sweep_grace_s,
                    recover_grace_s=settings.recover_grace_s,
                    recover_max_age_s=settings.recover_max_age_s,
                )
            )
            for _ in range(settings.delivery_workers):
                tasks.create_task(alerter.delivery_worker(stop))
    finally:
        for notifier in notifiers.values():
            await notifier.aclose()
        await bus.close()
        await store.close()
        log.info("alerter_stopped")


def main() -> None:
    settings = AlerterSettings()
    configure_logging("alerter", settings.log_level, json=settings.log_json)
    # httpx logs every request URL at INFO, and a Telegram URL carries the bot token.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    start_metrics_server(settings.metrics_port, component="alerter")

    async def _main() -> None:
        stop = asyncio.Event()
        install_signal_handlers(stop)
        await run(settings, stop)

    asyncio.run(_main())


if __name__ == "__main__":
    main()
