"""Live fan-out of metric batches to WebSocket clients.

Each API process runs one :class:`LiveHub`, which tails ``metrics.v1`` (no consumer
group, so every API replica sees every message) only while at least one client is
connected. Each batch is decoded and serialised once, then queued for the clients
subscribed to its device. A slow client loses its oldest queued messages instead of
slowing the hub down or growing memory without bound.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

import structlog
from pydantic import ValidationError

from netsight_backend.api.observability import LIVE_MESSAGES, WS_DROPPED
from netsight_common.bus import BusError, Delivery, MessageBus
from netsight_common.schemas import MetricBatch, Topic, decode

log = structlog.stdlib.get_logger(__name__)

MAX_RETRY_S = 10.0


@dataclass(frozen=True, slots=True)
class LiveMessage:
    device: str
    ingested_at_ms: int
    text: str


@dataclass(eq=False, slots=True)
class Subscription:
    queue: asyncio.Queue[LiveMessage]
    devices: frozenset[str] | None = frozenset()
    """Devices this client follows; ``None`` follows every device."""
    dropped: int = 0

    def wants(self, device: str) -> bool:
        return self.devices is None or device in self.devices

    def offer(self, message: LiveMessage) -> None:
        if self.queue.full():
            self.queue.get_nowait()
            self.dropped += 1
            WS_DROPPED.inc()
        self.queue.put_nowait(message)


@dataclass(slots=True)
class _State:
    subscriptions: set[Subscription] = field(default_factory=set)
    has_clients: asyncio.Event = field(default_factory=asyncio.Event)


class LiveHub:
    def __init__(
        self,
        bus: MessageBus,
        *,
        topic: str = Topic.METRICS,
        queue_size: int = 1_000,
        read_count: int = 500,
        block_ms: int = 2_000,
    ) -> None:
        self._bus = bus
        self._topic = topic
        self._queue_size = queue_size
        self._read_count = read_count
        self._block_ms = block_ms
        self._state = _State()

    @property
    def clients(self) -> int:
        return len(self._state.subscriptions)

    def subscribe(self) -> Subscription:
        subscription = Subscription(queue=asyncio.Queue(maxsize=self._queue_size))
        self._state.subscriptions.add(subscription)
        self._state.has_clients.set()
        return subscription

    def unsubscribe(self, subscription: Subscription) -> None:
        self._state.subscriptions.discard(subscription)
        if not self._state.subscriptions:
            self._state.has_clients.clear()

    async def run(self) -> None:
        """Tail the bus until cancelled; idle (no reads) while no client is connected."""
        retry_s = 0.5
        while True:
            await self._state.has_clients.wait()
            cursor = "$"  # only what is new from the moment someone watches
            while self._state.subscriptions:
                try:
                    cursor, deliveries = await self._bus.tail(
                        self._topic, cursor, count=self._read_count, block_ms=self._block_ms
                    )
                except BusError as exc:
                    log.warning("live_tail_failed", error=str(exc), retry_s=retry_s)
                    await asyncio.sleep(retry_s)
                    retry_s = min(retry_s * 2, MAX_RETRY_S)
                    continue
                retry_s = 0.5
                LIVE_MESSAGES.inc(len(deliveries))
                for delivery in deliveries:
                    self.dispatch(delivery)

    def dispatch(self, delivery: Delivery) -> int:
        """Queue one bus message for the interested clients; return how many got it."""
        try:
            batch = decode(MetricBatch, delivery.payload)
        except ValidationError:
            log.debug("live_message_skipped", message_id=delivery.id)
            return 0
        targets = [s for s in self._state.subscriptions if s.wants(batch.device)]
        if not targets:
            return 0
        message = LiveMessage(
            device=batch.device,
            ingested_at_ms=delivery.ingested_at_ms,
            text=json.dumps(
                {
                    "type": "metrics",
                    "device": batch.device,
                    "t": int(batch.ts.timestamp() * 1000),
                    "source": batch.source,
                    "ingested_at_ms": delivery.ingested_at_ms,
                    "samples": [
                        {"metric": s.metric, "interface": s.interface, "value": s.value}
                        for s in batch.samples
                    ],
                },
                separators=(",", ":"),
            ),
        )
        for subscription in targets:
            subscription.offer(message)
        return len(targets)
