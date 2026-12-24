"""Redis Streams implementation of :class:`MessageBus` (ADR-0001)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError

from netsight_common.bus.base import BusError, Delivery, parse_stream_id

_FIELD = b"d"


def _text(value: bytes | str) -> str:
    return value.decode() if isinstance(value, bytes) else value


class RedisStreamsBus:
    """``XADD``/``XREADGROUP``/``XACK``/``XAUTOCLAIM`` on Redis >= 7.

    Each topic is one stream. Streams are capped with ``MAXLEN ~ maxlen`` so a stopped
    consumer cannot exhaust Redis memory; consumer lag is exposed to make data loss from
    trimming visible.
    """

    def __init__(self, client: Redis, *, maxlen: int = 500_000) -> None:
        self._redis = client
        self._maxlen = maxlen

    @classmethod
    def from_url(cls, url: str, *, maxlen: int = 500_000) -> RedisStreamsBus:
        client = Redis.from_url(url, decode_responses=False, protocol=2)
        return cls(client, maxlen=maxlen)

    async def publish(self, topic: str, payload: bytes) -> str:
        try:
            message_id = await self._redis.xadd(
                topic, {_FIELD: payload}, maxlen=self._maxlen, approximate=True
            )
        except RedisError as exc:
            raise BusError(str(exc)) from exc
        return _text(message_id)

    async def publish_many(self, topic: str, payloads: Sequence[bytes]) -> list[str]:
        if not payloads:
            return []
        try:
            async with self._redis.pipeline(transaction=False) as pipe:
                for payload in payloads:
                    pipe.xadd(topic, {_FIELD: payload}, maxlen=self._maxlen, approximate=True)
                results = await pipe.execute()
        except RedisError as exc:
            raise BusError(str(exc)) from exc
        return [_text(message_id) for message_id in results]

    async def ensure_group(self, topic: str, group: str, *, from_latest: bool = False) -> None:
        try:
            start = "$" if from_latest else "0"
            await self._redis.xgroup_create(topic, group, id=start, mkstream=True)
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
        try:
            groups = await self._redis.xinfo_groups(topic)
        except ResponseError:
            return None
        except RedisError as exc:
            raise BusError(str(exc)) from exc
        for info in cast("list[dict[Any, Any]]", groups):
            name = info.get("name", info.get(b"name"))
            if name is not None and _text(name) == group:
                lag = info.get("lag", info.get(b"lag"))
                return int(lag) if lag is not None else None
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
