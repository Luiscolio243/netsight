"""Bounded, non-blocking publishing from the edge (ADR-0005).

Collectors hand messages over without waiting for the broker. If the broker is down,
messages accumulate up to ``max_buffer``; beyond that the *oldest* are dropped (fresh
data is more useful for monitoring) and counted.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections import deque

import structlog
from prometheus_client import Counter, Gauge

from netsight_common.bus import BusError, MessageBus

log = structlog.stdlib.get_logger(__name__)

PUBLISHED = Counter("netsight_agent_published_total", "Messages published", ["topic"])
DROPPED = Counter("netsight_agent_dropped_total", "Messages dropped because the buffer was full")
PUBLISH_ERRORS = Counter("netsight_agent_publish_errors_total", "Failed publish attempts")
BUFFERED = Gauge("netsight_agent_buffered_messages", "Messages waiting to be published")


class BufferedPublisher:
    def __init__(
        self,
        bus: MessageBus,
        *,
        max_buffer: int = 20_000,
        max_batch: int = 500,
        retry_initial_s: float = 0.5,
        retry_max_s: float = 15.0,
    ) -> None:
        self._bus = bus
        self._buffer: deque[tuple[str, bytes]] = deque()
        self._max_buffer = max_buffer
        self._max_batch = max_batch
        self._retry_initial_s = retry_initial_s
        self._retry_max_s = retry_max_s
        self._ready = asyncio.Event()
        self.dropped = 0

    def __len__(self) -> int:
        return len(self._buffer)

    def submit(self, topic: str, payload: bytes) -> None:
        """Queue a message; never blocks."""
        if len(self._buffer) >= self._max_buffer:
            self._buffer.popleft()
            self.dropped += 1
            DROPPED.inc()
        self._buffer.append((topic, payload))
        BUFFERED.set(len(self._buffer))
        self._ready.set()

    async def run(self, stop: asyncio.Event) -> None:
        delay = self._retry_initial_s
        while not stop.is_set() or self._buffer:
            if not self._buffer:
                self._ready.clear()
                waiter = asyncio.ensure_future(self._ready.wait())
                stopper = asyncio.ensure_future(stop.wait())
                await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
                for task in (waiter, stopper):
                    task.cancel()
                continue
            if await self.flush_once():
                delay = self._retry_initial_s
                continue
            if stop.is_set():  # broker down during shutdown: give up on what is left
                log.warning("publisher_shutdown_with_backlog", messages=len(self._buffer))
                return
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=delay)
            delay = min(delay * 2, self._retry_max_s)

    async def flush_once(self) -> bool:
        """Publish up to ``max_batch`` buffered messages. Returns ``False`` on bus failure."""
        batch: list[tuple[str, bytes]] = []
        while self._buffer and len(batch) < self._max_batch:
            batch.append(self._buffer.popleft())
        by_topic: dict[str, list[bytes]] = {}
        for topic, payload in batch:
            by_topic.setdefault(topic, []).append(payload)
        published: set[str] = set()
        try:
            for topic, payloads in by_topic.items():
                await self._bus.publish_many(topic, payloads)
                published.add(topic)
                PUBLISHED.labels(topic).inc(len(payloads))
        except BusError as exc:
            PUBLISH_ERRORS.inc()
            log.warning("publish_failed", error=str(exc), backlog=len(self._buffer) + len(batch))
            unsent = [item for item in batch if item[0] not in published]
            for item in reversed(unsent):
                if len(self._buffer) >= self._max_buffer:
                    self.dropped += 1
                    DROPPED.inc()
                    continue
                self._buffer.appendleft(item)
            BUFFERED.set(len(self._buffer))
            return False
        BUFFERED.set(len(self._buffer))
        return True
