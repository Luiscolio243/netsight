"""In-process implementation of :class:`MessageBus` with Redis Streams semantics.

Used by unit tests and for running components without a broker. Not shared between
processes.
"""

from __future__ import annotations

import asyncio
import bisect
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from netsight_common.bus.base import Delivery, parse_stream_id


@dataclass(slots=True)
class _Pending:
    consumer: str
    delivered_at: float
    deliveries: int


@dataclass(slots=True)
class _Group:
    next_index: int = 0
    pending: dict[str, _Pending] = field(default_factory=dict)


@dataclass(slots=True)
class _Stream:
    entries: list[tuple[str, bytes]] = field(default_factory=list)
    first_index: int = 0
    """Absolute index of ``entries[0]``; grows as old entries are trimmed."""
    groups: dict[str, _Group] = field(default_factory=dict)
    last_ms: int = 0
    last_seq: int = 0


class InMemoryBus:
    def __init__(self, *, maxlen: int = 100_000, clock: Callable[[], float] | None = None) -> None:
        self._maxlen = maxlen
        self._streams: dict[str, _Stream] = {}
        self._changed = asyncio.Condition()
        self._clock = clock or time.monotonic
        self.closed = False

    # -- helpers -------------------------------------------------------------------------
    def _stream(self, topic: str) -> _Stream:
        return self._streams.setdefault(topic, _Stream())

    def _next_id(self, stream: _Stream) -> str:
        now_ms = int(time.time() * 1000)
        if now_ms > stream.last_ms:
            stream.last_ms, stream.last_seq = now_ms, 0
        else:
            stream.last_seq += 1
        return f"{stream.last_ms}-{stream.last_seq}"

    def _payload(self, stream: _Stream, message_id: str) -> bytes | None:
        for mid, payload in stream.entries:
            if mid == message_id:
                return payload
        return None

    # -- MessageBus ----------------------------------------------------------------------
    async def publish(self, topic: str, payload: bytes) -> str:
        return (await self.publish_many(topic, [payload]))[0]

    async def publish_many(self, topic: str, payloads: Sequence[bytes]) -> list[str]:
        stream = self._stream(topic)
        ids = []
        for payload in payloads:
            message_id = self._next_id(stream)
            stream.entries.append((message_id, payload))
            ids.append(message_id)
        overflow = len(stream.entries) - self._maxlen
        if overflow > 0:
            del stream.entries[:overflow]
            stream.first_index += overflow
        async with self._changed:
            self._changed.notify_all()
        return ids

    async def ensure_group(self, topic: str, group: str, *, from_latest: bool = False) -> None:
        stream = self._stream(topic)
        start = stream.first_index + len(stream.entries) if from_latest else stream.first_index
        stream.groups.setdefault(group, _Group(next_index=start))

    async def read_group(
        self, topic: str, group: str, consumer: str, *, count: int, block_ms: int
    ) -> list[Delivery]:
        deadline = self._clock() + block_ms / 1000
        while True:
            deliveries = self._take_new(topic, group, consumer, count)
            remaining = deadline - self._clock()
            if deliveries or remaining <= 0:
                return deliveries
            async with self._changed:
                try:
                    await asyncio.wait_for(self._changed.wait(), timeout=remaining)
                except TimeoutError:
                    return self._take_new(topic, group, consumer, count)

    def _take_new(self, topic: str, group: str, consumer: str, count: int) -> list[Delivery]:
        stream = self._stream(topic)
        state = stream.groups[group]
        start = max(state.next_index, stream.first_index)
        offset = start - stream.first_index
        batch = stream.entries[offset : offset + count]
        state.next_index = start + len(batch)
        now = self._clock()
        out = []
        for message_id, payload in batch:
            state.pending[message_id] = _Pending(consumer=consumer, delivered_at=now, deliveries=1)
            out.append(
                Delivery(
                    id=message_id,
                    topic=topic,
                    payload=payload,
                    attempt=1,
                    ingested_at_ms=parse_stream_id(message_id)[0],
                )
            )
        return out

    async def claim_stale(
        self, topic: str, group: str, consumer: str, *, min_idle_ms: int, count: int
    ) -> list[Delivery]:
        stream = self._stream(topic)
        state = stream.groups[group]
        now = self._clock()
        out: list[Delivery] = []
        for message_id in sorted(state.pending, key=parse_stream_id):
            if len(out) >= count:
                break
            entry = state.pending[message_id]
            if (now - entry.delivered_at) * 1000 < min_idle_ms:
                continue
            payload = self._payload(stream, message_id)
            if payload is None:  # trimmed while pending: drop it, like XAUTOCLAIM does
                del state.pending[message_id]
                continue
            entry.consumer, entry.delivered_at = consumer, now
            entry.deliveries += 1
            out.append(
                Delivery(
                    id=message_id,
                    topic=topic,
                    payload=payload,
                    attempt=entry.deliveries,
                    ingested_at_ms=parse_stream_id(message_id)[0],
                )
            )
        return out

    async def ack(self, topic: str, group: str, ids: Sequence[str]) -> None:
        pending = self._stream(topic).groups[group].pending
        for message_id in ids:
            pending.pop(message_id, None)

    async def tail(
        self, topic: str, cursor: str, *, count: int, block_ms: int
    ) -> tuple[str, list[Delivery]]:
        stream = self._stream(topic)
        if cursor == "$":
            cursor = stream.entries[-1][0] if stream.entries else "0-0"
        deadline = self._clock() + block_ms / 1000
        while True:
            batch = self._after(stream, cursor, count)
            remaining = deadline - self._clock()
            if batch or remaining <= 0:
                break
            async with self._changed:
                try:
                    await asyncio.wait_for(self._changed.wait(), timeout=remaining)
                except TimeoutError:
                    batch = self._after(stream, cursor, count)
                    break
        deliveries = [
            Delivery(
                id=message_id,
                topic=topic,
                payload=payload,
                attempt=1,
                ingested_at_ms=parse_stream_id(message_id)[0],
            )
            for message_id, payload in batch
        ]
        return (batch[-1][0] if batch else cursor), deliveries

    @staticmethod
    def _after(stream: _Stream, cursor: str, count: int) -> list[tuple[str, bytes]]:
        start = bisect.bisect_right(
            stream.entries, parse_stream_id(cursor), key=lambda entry: parse_stream_id(entry[0])
        )
        return stream.entries[start : start + count]

    async def group_lag(self, topic: str, group: str) -> int | None:
        stream = self._stream(topic)
        state = stream.groups.get(group)
        if state is None:
            return None
        return stream.first_index + len(stream.entries) - max(state.next_index, stream.first_index)

    async def ping(self) -> bool:
        return not self.closed

    async def close(self) -> None:
        self.closed = True

    # -- test helpers --------------------------------------------------------------------
    def pending_count(self, topic: str, group: str) -> int:
        return len(self._stream(topic).groups[group].pending)

    def messages(self, topic: str) -> list[bytes]:
        return [payload for _, payload in self._stream(topic).entries]
