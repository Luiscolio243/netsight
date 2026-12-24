"""Generic consumer loop on top of any :class:`MessageBus`.

Responsibilities: create the group, read new messages, periodically reclaim messages
left pending by crashed consumers, acknowledge only after the handler succeeds, and move
poison messages to a dead-letter topic instead of retrying them forever.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

import structlog
from prometheus_client import Counter, Gauge, Histogram

from netsight_common.bus.base import BusError, Delivery, MessageBus
from netsight_common.schemas import DeadLetter, dead_letter_topic, encode

log = structlog.stdlib.get_logger(__name__)

CONSUMED = Counter(
    "netsight_bus_messages_consumed_total",
    "Messages acknowledged after successful handling",
    ["topic", "group"],
)
DEAD_LETTERED = Counter(
    "netsight_bus_dead_lettered_total",
    "Messages moved to the dead-letter topic",
    ["topic", "group"],
)
HANDLER_ERRORS = Counter(
    "netsight_bus_handler_errors_total",
    "Handler failures (messages stay pending and are retried)",
    ["topic", "group"],
)
LAG = Gauge(
    "netsight_bus_consumer_lag",
    "Messages in the topic not yet delivered to the group",
    ["topic", "group"],
)
QUEUE_TIME = Histogram(
    "netsight_bus_queue_seconds",
    "Time between a message entering the bus and the consumer handling it",
    ["topic", "group"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 300),
)


@dataclass(frozen=True, slots=True)
class Rejected:
    """A message the handler can never process (e.g. invalid payload)."""

    delivery: Delivery
    reason: str


Handler = Callable[[Sequence[Delivery]], Awaitable[Sequence[Rejected]]]


@dataclass(frozen=True, slots=True)
class ConsumerOptions:
    batch_size: int = 500
    block_ms: int = 1000
    claim_idle_ms: int = 30_000
    claim_interval_s: float = 10.0
    max_attempts: int = 5
    retry_backoff_s: float = 1.0
    retry_backoff_max_s: float = 30.0
    from_latest: bool = False
    """A group created by this consumer skips the messages already in the topic."""


class StreamConsumer:
    def __init__(
        self,
        bus: MessageBus,
        *,
        topic: str,
        group: str,
        consumer: str,
        handler: Handler,
        options: ConsumerOptions | None = None,
    ) -> None:
        self._bus = bus
        self._topic = topic
        self._group = group
        self._consumer = consumer
        self._handler = handler
        self._opts = options or ConsumerOptions()
        self._backoff = self._opts.retry_backoff_s
        self._log = log.bind(topic=topic, group=group, consumer=consumer)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():  # the broker may still be starting
            try:
                await self._bus.ensure_group(
                    self._topic, self._group, from_latest=self._opts.from_latest
                )
                break
            except BusError as exc:
                self._log.warning("bus_unavailable", error=str(exc))
                await self._sleep_backoff(stop)
        self._backoff = self._opts.retry_backoff_s
        self._log.info("consumer_started")
        last_claim = 0.0
        while not stop.is_set():
            try:
                if time.monotonic() - last_claim >= self._opts.claim_interval_s:
                    last_claim = time.monotonic()
                    await self._reclaim()
                    await self._update_lag()
                deliveries = await self._bus.read_group(
                    self._topic,
                    self._group,
                    self._consumer,
                    count=self._opts.batch_size,
                    block_ms=self._opts.block_ms,
                )
                if deliveries:
                    await self.process(deliveries)
            except BusError as exc:
                self._log.warning("bus_error", error=str(exc))
                await self._sleep_backoff(stop)
        self._log.info("consumer_stopped")

    async def process(self, deliveries: Sequence[Delivery]) -> bool:
        """Handle one batch. Returns ``True`` if it was acknowledged."""
        exhausted = [d for d in deliveries if d.attempt > self._opts.max_attempts]
        todo = [d for d in deliveries if d.attempt <= self._opts.max_attempts]
        if exhausted:
            await self._dead_letter(
                [Rejected(d, f"gave up after {d.attempt - 1} attempts") for d in exhausted]
            )
            await self._bus.ack(self._topic, self._group, [d.id for d in exhausted])
        if not todo:
            return True
        try:
            rejected = await self._handler(todo)
        except Exception:
            HANDLER_ERRORS.labels(self._topic, self._group).inc()
            self._log.exception("handler_failed", messages=len(todo))
            await asyncio.sleep(self._backoff)
            self._backoff = min(self._backoff * 2, self._opts.retry_backoff_max_s)
            return False
        self._backoff = self._opts.retry_backoff_s
        if rejected:
            await self._dead_letter(rejected)
        await self._bus.ack(self._topic, self._group, [d.id for d in todo])
        now_ms = time.time() * 1000
        queue_time = QUEUE_TIME.labels(self._topic, self._group)
        for delivery in todo:
            queue_time.observe(max(0.0, (now_ms - delivery.ingested_at_ms) / 1000))
        CONSUMED.labels(self._topic, self._group).inc(len(todo))
        return True

    async def _reclaim(self) -> None:
        stale = await self._bus.claim_stale(
            self._topic,
            self._group,
            self._consumer,
            min_idle_ms=self._opts.claim_idle_ms,
            count=self._opts.batch_size,
        )
        if stale:
            self._log.info("reclaimed_pending", messages=len(stale))
            await self.process(stale)

    async def _update_lag(self) -> None:
        lag = await self._bus.group_lag(self._topic, self._group)
        if lag is not None:
            LAG.labels(self._topic, self._group).set(lag)

    async def _dead_letter(self, rejected: Sequence[Rejected]) -> None:
        envelopes = [
            encode(
                DeadLetter(
                    topic=self._topic,
                    group=self._group,
                    message_id=r.delivery.id,
                    attempt=r.delivery.attempt,
                    reason=r.reason[:2048],
                    payload=r.delivery.payload.decode("utf-8", errors="replace"),
                )
            )
            for r in rejected
        ]
        await self._bus.publish_many(dead_letter_topic(self._topic), envelopes)
        DEAD_LETTERED.labels(self._topic, self._group).inc(len(rejected))
        for r in rejected:
            self._log.warning("dead_lettered", message_id=r.delivery.id, reason=r.reason[:200])

    async def _sleep_backoff(self, stop: asyncio.Event) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=self._backoff)
        self._backoff = min(self._backoff * 2, self._opts.retry_backoff_max_s)
