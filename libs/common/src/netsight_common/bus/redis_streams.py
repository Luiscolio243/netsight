"""Redis Streams implementation of :class:`MessageBus` (ADR-0001)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

import structlog
from prometheus_client import Counter, Gauge
from redis.asyncio import Redis
from redis.exceptions import OutOfMemoryError, RedisError, ResponseError

from netsight_common.bus.base import BusError, BusFullError, Delivery, parse_stream_id
from netsight_common.bus.budgets import StreamBudgets
from netsight_common.schemas import Topic

log = structlog.stdlib.get_logger(__name__)

REFUSED = Counter(
    "netsight_bus_refused_total",
    "Messages Redis refused because its memory was full (each retry counts again)",
    ["topic"],
)
CAPACITY = Gauge(
    "netsight_bus_capacity_messages",
    "Messages that fit in the topic's memory budget at their current average size",
    ["topic"],
)
for _topic in Topic:
    REFUSED.labels(_topic)  # export 0, so that Prometheus sees the first increase

_FIELD = b"d"
_ENTRY_OVERHEAD = 100
"""Bytes per message added to its payload, for the estimate used before the first measure."""
_TOLERANCE = 1.05
"""A stream this much over its budget is trimmed right away, not by the next publish."""
_MAX_TRIMS = 10


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


class RedisStreamsBus:
    """``XADD``/``XREADGROUP``/``XACK``/``XAUTOCLAIM`` on Redis >= 7.

    Each topic is one stream with a memory budget. Every publish also measures the stream
    and turns the budget into the ``MAXLEN`` of the next one, so the streams fit in Redis
    whatever the size of the messages. A consumer that stays behind for longer than the
    budget lasts loses the oldest messages; its lag shows how close it is.

    If Redis fills up anyway, ``XADD`` is refused and with it the trimming it does, so
    Redis would stay full forever. The bus then deletes what every group has already
    processed (``XTRIM`` still works) and tries once more.
    """

    def __init__(self, client: Redis, *, budgets: StreamBudgets | None = None) -> None:
        self._redis = client
        self._budgets = budgets or StreamBudgets()
        self._maxlen: dict[str, int] = {}

    @classmethod
    def from_url(cls, url: str, *, budgets: StreamBudgets | None = None) -> RedisStreamsBus:
        client = Redis.from_url(url, decode_responses=False, protocol=2)
        return cls(client, budgets=budgets)

    async def publish(self, topic: str, payload: bytes) -> str:
        return (await self.publish_many(topic, [payload]))[0]

    async def publish_many(self, topic: str, payloads: Sequence[bytes]) -> list[str]:
        if not payloads:
            return []
        try:
            ids = await self._append(topic, payloads)
            refused = [i for i, message_id in enumerate(ids) if message_id is None]
            if refused and await self._drop_processed(topic):
                retried = await self._append(topic, [payloads[i] for i in refused])
                for i, message_id in zip(refused, retried, strict=True):
                    ids[i] = message_id
        except RedisError as exc:
            raise BusError(str(exc)) from exc
        accepted = [message_id for message_id in ids if message_id is not None]
        if len(accepted) < len(ids):
            missing = len(ids) - len(accepted)
            REFUSED.labels(topic).inc(missing)
            msg = f"Redis memory is full: {missing} of {len(ids)} messages refused"
            raise BusFullError(msg)
        return accepted

    async def _append(self, topic: str, payloads: Sequence[bytes]) -> list[str | None]:
        """``XADD`` every payload; ``None`` marks the ones refused for lack of memory."""
        maxlen = self._maxlen.get(topic)
        if maxlen is None:  # first publish of this process: go by the payloads
            mean = sum(map(len, payloads)) / len(payloads) + _ENTRY_OVERHEAD
            maxlen = self._maxlen[topic] = max(1, int(self._budgets.bytes_for(topic) / mean))
        async with self._redis.pipeline(transaction=False) as pipe:
            for payload in payloads:
                pipe.xadd(topic, {_FIELD: payload}, maxlen=maxlen, approximate=True)
            pipe.xlen(topic)
            pipe.memory_usage(topic)
            *added, length, used = await pipe.execute(raise_on_error=False)
        for _ in range(_MAX_TRIMS):
            if not self._over_budget(topic, length, used):
                break
            # Old messages smaller than the average free less than expected: go on.
            async with self._redis.pipeline(transaction=False) as pipe:
                pipe.xtrim(topic, maxlen=self._maxlen[topic], approximate=False)
                pipe.xlen(topic)
                pipe.memory_usage(topic)
                _, length, used = await pipe.execute(raise_on_error=False)
        ids: list[str | None] = []
        for result in added:
            if isinstance(result, Exception) and not isinstance(result, OutOfMemoryError):
                raise result
            ids.append(None if isinstance(result, Exception) else _text(result))
        return ids

    def _over_budget(self, topic: str, length: object, used: object) -> bool:
        """Turn a measure of the stream into its next ``MAXLEN``; tell whether to trim now."""
        over = False
        # Without MEMORY USAGE (some restricted servers) the first estimate stays.
        if isinstance(length, int) and isinstance(used, int) and length > 0 and used > 0:
            budget = self._budgets.bytes_for(topic)
            self._maxlen[topic] = max(1, budget * length // used)
            over = used > budget * _TOLERANCE
        CAPACITY.labels(topic).set(self._maxlen[topic])
        return over

    async def _drop_processed(self, topic: str) -> int:
        """Delete the messages that every group of their topic has acknowledged.

        Looks at every topic: the one being written is rarely the one that filled Redis.
        """
        removed = 0
        for name in {*Topic, topic}:
            first_needed = await self._first_needed_id(name)
            if first_needed is not None:
                removed += await self._redis.xtrim(name, minid=first_needed, approximate=False)
        log.warning("redis_full", topic=topic, processed_messages_dropped=removed)
        return removed

    async def _first_needed_id(self, topic: str) -> str | None:
        """Oldest id some group has not acknowledged; ``None`` if the topic has no groups."""
        try:
            groups = await self._redis.xinfo_groups(topic)
        except ResponseError:  # no such topic
            return None
        needed: list[tuple[int, int]] = []
        for group in groups:
            ms, seq = parse_stream_id(_text(group["last-delivered-id"]))
            needed.append((ms, seq + 1))
            if group["pending"]:
                pending = await self._redis.xpending(topic, _text(group["name"]))
                if pending["min"] is not None:
                    needed.append(parse_stream_id(_text(pending["min"])))
        if not needed:
            return None
        ms, seq = min(needed)
        return f"{ms}-{seq}"

    async def ensure_group(self, topic: str, group: str, *, from_latest: bool = False) -> None:
        try:
            start = "$" if from_latest else "0"
            await self._redis.xgroup_create(topic, group, id=start, mkstream=True)
        except OutOfMemoryError as exc:
            # Refused before Redis looks whether the group exists. If it does, its consumer
            # must be able to start: reading is what lets the memory be freed.
            if not await self._has_group(topic, group):
                raise BusFullError(str(exc)) from exc
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise BusError(str(exc)) from exc
        except RedisError as exc:
            raise BusError(str(exc)) from exc

    async def read_group(
        self, topic: str, group: str, consumer: str, *, count: int, block_ms: int
    ) -> list[Delivery]:
        try:
            response = await self._redis.xreadgroup(
                group, consumer, {topic: ">"}, count=count, block=block_ms
            )
        except ResponseError as exc:
            if "NOGROUP" in str(exc):  # stream deleted under us: recreate and retry later
                await self.ensure_group(topic, group)
                return []
            raise BusError(str(exc)) from exc
        except RedisError as exc:
            raise BusError(str(exc)) from exc
        deliveries: list[Delivery] = []
        for _stream, entries in cast("list[tuple[bytes, list[Any]]]", response or []):
            deliveries.extend(self._deliveries(topic, entries, attempts=None))
        return deliveries

    async def claim_stale(
        self, topic: str, group: str, consumer: str, *, min_idle_ms: int, count: int
    ) -> list[Delivery]:
        try:
            result = await self._redis.xautoclaim(
                topic, group, consumer, min_idle_time=min_idle_ms, start_id="0-0", count=count
            )
            entries = [entry for entry in result[1] if entry and entry[1]]
            if not entries:
                return []
            ids = [_text(entry[0]) for entry in entries]
            pending = await self._redis.xpending_range(
                topic, group, min=ids[0], max=ids[-1], count=len(ids) * 2
            )
        except RedisError as exc:
            raise BusError(str(exc)) from exc
        attempts = {
            _text(item["message_id"]): int(item["times_delivered"])
            for item in cast("list[dict[str, Any]]", pending)
        }
        return self._deliveries(topic, entries, attempts=attempts)

    async def ack(self, topic: str, group: str, ids: Sequence[str]) -> None:
        if not ids:
            return
        try:
            await self._redis.xack(topic, group, *ids)
        except RedisError as exc:
            raise BusError(str(exc)) from exc

    async def tail(
        self, topic: str, cursor: str, *, count: int, block_ms: int
    ) -> tuple[str, list[Delivery]]:
        try:
            if cursor == "$":  # resolve now, so no message between two calls is missed
                newest = cast("list[Any]", await self._redis.xrevrange(topic, count=1))
                cursor = _text(newest[0][0]) if newest else "0-0"
            response = await self._redis.xread(
                {topic: cursor}, count=count, block=block_ms if block_ms > 0 else None
            )
        except RedisError as exc:
            raise BusError(str(exc)) from exc
        deliveries: list[Delivery] = []
        for _stream, entries in cast("list[tuple[bytes, list[Any]]]", response or []):
            if entries:
                cursor = _text(entries[-1][0])
            deliveries.extend(self._deliveries(topic, entries, attempts=None))
        return cursor, deliveries

    async def group_lag(self, topic: str, group: str) -> int | None:
        info = await self._group_info(topic, group)
        lag = info.get("lag", info.get(b"lag")) if info else None
        return int(lag) if lag is not None else None

    async def _has_group(self, topic: str, group: str) -> bool:
        return await self._group_info(topic, group) is not None

    async def _group_info(self, topic: str, group: str) -> dict[Any, Any] | None:
        try:
            groups = await self._redis.xinfo_groups(topic)
        except ResponseError:
            return None
        except RedisError as exc:
            raise BusError(str(exc)) from exc
        for info in cast("list[dict[Any, Any]]", groups):
            name = info.get("name", info.get(b"name"))
            if name is not None and _text(name) == group:
                return info
        return None

    async def ping(self) -> bool:
        try:
            return bool(await self._redis.ping())
        except RedisError:
            return False

    async def close(self) -> None:
        await self._redis.aclose()

    @staticmethod
    def _deliveries(
        topic: str, entries: Sequence[Any], *, attempts: dict[str, int] | None
    ) -> list[Delivery]:
        out = []
        for raw_id, fields in entries:
            message_id = _text(raw_id)
            payload = fields.get(_FIELD) if fields else None
            if payload is None:
                continue
            out.append(
                Delivery(
                    id=message_id,
                    topic=topic,
                    payload=bytes(payload),
                    attempt=(attempts or {}).get(message_id, 1),
                    ingested_at_ms=parse_stream_id(message_id)[0],
                )
            )
        return out
