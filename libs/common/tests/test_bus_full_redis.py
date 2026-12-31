"""The bus against a real Redis with very little memory (ADR-0001).

These tests fill the server and delete everything in it, so they only run against a
disposable one, given in ``NETSIGHT_TEST_SMALL_REDIS_URL``. To start it::

    docker run -d --rm --name netsight-redis-small -p 127.0.0.1:6398:6379 \\
        redis:8.12.2-alpine redis-server --save "" --maxmemory 8mb
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from redis.asyncio import Redis
from redis.exceptions import OutOfMemoryError

from netsight_common.bus import BusError, MessageBus, create_bus
from netsight_common.schemas import Topic

_URL = os.environ.get("NETSIGHT_TEST_SMALL_REDIS_URL", "")
_MIB = 1024 * 1024
_MAX_MEMORY = 8 * _MIB
_BUDGET_MB = 3

pytestmark = [
    pytest.mark.redis,
    pytest.mark.skipif(not _URL, reason="NETSIGHT_TEST_SMALL_REDIS_URL not set"),
]

PROBE = b"p" * 310  # one probe run
POLL = b"s" * 2_800  # one SNMP poll of a device with 4 interfaces
BIG_POLL = b"b" * 29_000  # the same for a 48-port switch


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    client = Redis.from_url(_URL, protocol=2)
    limit = int((await client.config_get("maxmemory"))["maxmemory"])
    if limit != _MAX_MEMORY:  # never flush a server that was not started for this
        pytest.fail(f"expected a disposable Redis with --maxmemory 8mb, found {limit} bytes")
    await client.flushall()
    yield client
    await client.config_set("maxmemory", _MAX_MEMORY)
    await client.flushall()
    await client.aclose()


@pytest.fixture
async def bus(redis: Redis, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[MessageBus]:
    monkeypatch.setenv("NETSIGHT_BUS_BUDGET_METRICS_MB", str(_BUDGET_MB))
    impl = create_bus(_URL)
    for group in ("writer", "detector"):
        await impl.ensure_group(Topic.METRICS, group)
    yield impl
    await impl.close()


async def _consume(bus: MessageBus, group: str) -> list[bytes]:
    seen: list[bytes] = []
    while deliveries := await bus.read_group(Topic.METRICS, group, "c", count=500, block_ms=1):
        await bus.ack(Topic.METRICS, group, [d.id for d in deliveries])
        seen += [d.payload for d in deliveries]
    return seen


async def _fill(redis: Redis, topic: str, payload: bytes) -> int:
    """Append without any cap until Redis refuses, as the previous version did."""
    refused = False
    while not refused:
        async with redis.pipeline(transaction=False) as pipe:
            for _ in range(100):
                pipe.xadd(topic, {b"d": payload})
            results = await pipe.execute(raise_on_error=False)
        refused = any(isinstance(r, OutOfMemoryError) for r in results)
    # Client buffers come and go, so usage hovers around the limit: make it clearly full.
    used = int((await redis.info("memory"))["used_memory"])
    await redis.config_set("maxmemory", min(used, _MAX_MEMORY) - 300_000)
    return int(await redis.xlen(topic))


@pytest.mark.parametrize(
    "rounds",
    [
        pytest.param([(PROBE, POLL)], id="simulated-fleet"),
        pytest.param([(BIG_POLL,)], id="48-port-switches"),
        pytest.param([(PROBE,), (BIG_POLL,)], id="small-then-big"),
        pytest.param([(BIG_POLL,), (PROBE,)], id="big-then-small"),
    ],
)
async def test_a_topic_stays_within_its_memory_budget(
    bus: MessageBus, redis: Redis, rounds: list[tuple[bytes, ...]]
) -> None:
    peak = 0
    for mix in rounds:  # each one publishes three times the budget
        batch = list(mix) * (100_000 // sum(map(len, mix)))
        for _ in range(3 * _BUDGET_MB * _MIB // sum(map(len, batch))):
            await bus.publish_many(Topic.METRICS, batch)
            peak = max(peak, int(await redis.memory_usage(Topic.METRICS) or 0))
    assert peak <= 1.15 * _BUDGET_MB * _MIB
    kept = int(await redis.memory_usage(Topic.METRICS) or 0)
    assert kept >= 0.9 * _BUDGET_MB * _MIB  # the budget is used, not wasted


async def test_a_short_consumer_outage_loses_nothing(bus: MessageBus) -> None:
    sent = [f"{i:06d}".encode() + POLL for i in range(900)]  # ~2.7 MB, below the budget
    for i in range(0, len(sent), 100):
        await bus.publish_many(Topic.METRICS, sent[i : i + 100])
        await _consume(bus, "detector")  # the other group keeps up and does not matter
    assert await _consume(bus, "writer") == sent


async def test_a_full_redis_recovers_by_dropping_processed_messages(
    bus: MessageBus, redis: Redis
) -> None:
    await _fill(redis, Topic.METRICS, POLL)
    await _consume(bus, "writer")
    await _consume(bus, "detector")
    # Any topic: alerts must get out even if it was the metrics that filled the memory.
    await bus.publish(Topic.ANOMALIES, b"alert")
    await bus.publish_many(Topic.METRICS, [POLL] * 50)
    assert await _consume(bus, "writer") == [POLL] * 50


async def test_a_full_redis_never_drops_what_a_group_still_needs(
    bus: MessageBus, redis: Redis
) -> None:
    added = await _fill(redis, Topic.METRICS, POLL)
    await _consume(bus, "detector")  # the writer is down and has read nothing
    with pytest.raises(BusError):
        await bus.publish(Topic.SYSLOG, POLL)
    assert await redis.xlen(Topic.METRICS) == added

    taken = await bus.read_group(Topic.METRICS, "writer", "crashed", count=500, block_ms=1)
    await bus.ack(Topic.METRICS, "writer", [d.id for d in taken[:400]])
    await bus.publish(Topic.SYSLOG, POLL)  # 400 messages were done: enough room
    assert await redis.xlen(Topic.METRICS) == added - 400
    stale = await bus.claim_stale(Topic.METRICS, "writer", "w", min_idle_ms=0, count=500)
    assert [d.id for d in stale] == [d.id for d in taken[400:]]


async def test_a_consumer_can_restart_while_redis_is_full(bus: MessageBus, redis: Redis) -> None:
    added = await _fill(redis, Topic.METRICS, POLL)
    await bus.ensure_group(Topic.METRICS, "writer")  # XGROUP CREATE is refused when full
    assert len(await _consume(bus, "writer")) == added
    with pytest.raises(BusError):
        await bus.ensure_group(Topic.METRICS, "new-group")
