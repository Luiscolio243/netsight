"""The same behavioural contract for every MessageBus implementation.

Runs against the in-memory bus, against Redis Streams on fakeredis and, when
``NETSIGHT_TEST_REDIS_URL`` is set, against a real Redis server.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import AsyncIterator

import fakeredis
import pytest

from netsight_common.bus import InMemoryBus, MessageBus, RedisStreamsBus, create_bus

_REAL_REDIS = os.environ.get("NETSIGHT_TEST_REDIS_URL")


@pytest.fixture(
    params=[
        "memory",
        "fakeredis",
        pytest.param(
            "redis",
            marks=[
                pytest.mark.redis,
                pytest.mark.skipif(not _REAL_REDIS, reason="NETSIGHT_TEST_REDIS_URL not set"),
            ],
        ),
    ]
)
async def bus(request: pytest.FixtureRequest) -> AsyncIterator[MessageBus]:
    impl: MessageBus
    if request.param == "memory":
        impl = InMemoryBus(maxlen=1000)
    elif request.param == "fakeredis":
        impl = RedisStreamsBus(fakeredis.FakeAsyncRedis(), maxlen=1000)
    else:
        assert _REAL_REDIS is not None
        impl = RedisStreamsBus.from_url(_REAL_REDIS, maxlen=1000)
    yield impl
    await impl.close()


@pytest.fixture
def topic() -> str:
    return f"test.{uuid.uuid4().hex}"


async def test_publish_then_read_in_order(bus: MessageBus, topic: str) -> None:
    await bus.ensure_group(topic, "g")
    ids = await bus.publish_many(topic, [b"a", b"b", b"c"])
    deliveries = await bus.read_group(topic, "g", "c1", count=10, block_ms=10)
    assert [d.payload for d in deliveries] == [b"a", b"b", b"c"]
    assert [d.id for d in deliveries] == ids
    assert all(d.attempt == 1 and d.topic == topic for d in deliveries)
    assert all(abs(d.ingested_at_ms - time.time() * 1000) < 60_000 for d in deliveries)


async def test_group_created_late_sees_retained_messages(bus: MessageBus, topic: str) -> None:
    await bus.publish(topic, b"early")
    await bus.ensure_group(topic, "late")
    deliveries = await bus.read_group(topic, "late", "c1", count=10, block_ms=10)
    assert [d.payload for d in deliveries] == [b"early"]


async def test_group_created_from_latest_skips_retained_messages(
    bus: MessageBus, topic: str
) -> None:
    await bus.publish(topic, b"history")
    await bus.ensure_group(topic, "live", from_latest=True)
    await bus.publish(topic, b"new")
    deliveries = await bus.read_group(topic, "live", "c1", count=10, block_ms=10)
    assert [d.payload for d in deliveries] == [b"new"]
    await bus.ensure_group(topic, "live", from_latest=True)  # existing: keeps its position
    await bus.publish(topic, b"newer")
    deliveries = await bus.read_group(topic, "live", "c1", count=10, block_ms=10)
    assert [d.payload for d in deliveries] == [b"newer"]


async def test_ensure_group_is_idempotent(bus: MessageBus, topic: str) -> None:
    await bus.ensure_group(topic, "g")
    await bus.publish(topic, b"x")
    await bus.ensure_group(topic, "g")
    assert len(await bus.read_group(topic, "g", "c1", count=10, block_ms=10)) == 1


async def test_groups_are_independent(bus: MessageBus, topic: str) -> None:
    await bus.ensure_group(topic, "writer")
    await bus.ensure_group(topic, "detector")
    await bus.publish(topic, b"x")
    assert len(await bus.read_group(topic, "writer", "w1", count=10, block_ms=10)) == 1
    assert len(await bus.read_group(topic, "detector", "d1", count=10, block_ms=10)) == 1


async def test_consumers_of_one_group_share_the_work(bus: MessageBus, topic: str) -> None:
    await bus.ensure_group(topic, "g")
    await bus.publish_many(topic, [b"1", b"2"])
    first = await bus.read_group(topic, "g", "c1", count=1, block_ms=10)
    second = await bus.read_group(topic, "g", "c2", count=10, block_ms=10)
    assert [d.payload for d in first + second] == [b"1", b"2"]


async def test_read_returns_empty_after_block_timeout(bus: MessageBus, topic: str) -> None:
    await bus.ensure_group(topic, "g")
    assert await bus.read_group(topic, "g", "c1", count=10, block_ms=20) == []


async def test_unacked_messages_can_be_reclaimed(bus: MessageBus, topic: str) -> None:
    await bus.ensure_group(topic, "g")
    await bus.publish_many(topic, [b"a", b"b"])
    first = await bus.read_group(topic, "g", "crashed", count=10, block_ms=10)
    await bus.ack(topic, "g", [first[0].id])

    reclaimed = await bus.claim_stale(topic, "g", "survivor", min_idle_ms=0, count=10)
    assert [d.payload for d in reclaimed] == [b"b"]
    assert reclaimed[0].attempt == 2

    await bus.ack(topic, "g", [reclaimed[0].id])
    assert await bus.claim_stale(topic, "g", "survivor", min_idle_ms=0, count=10) == []


async def test_recent_pending_messages_are_not_reclaimed(bus: MessageBus, topic: str) -> None:
    await bus.ensure_group(topic, "g")
    await bus.publish(topic, b"a")
    await bus.read_group(topic, "g", "c1", count=10, block_ms=10)
    assert await bus.claim_stale(topic, "g", "c2", min_idle_ms=60_000, count=10) == []


async def test_group_lag(bus: MessageBus, topic: str) -> None:
    await bus.ensure_group(topic, "g")
    await bus.publish_many(topic, [b"1", b"2", b"3"])
    lag_before = await bus.group_lag(topic, "g")
    await bus.read_group(topic, "g", "c1", count=2, block_ms=10)
    lag_after = await bus.group_lag(topic, "g")
    if lag_before is not None and lag_after is not None:  # optional capability
        assert (lag_before, lag_after) == (3, 1)


async def test_ping(bus: MessageBus) -> None:
    assert await bus.ping()


def test_create_bus_from_url() -> None:
    assert isinstance(create_bus("memory://"), InMemoryBus)
    assert isinstance(create_bus("redis://localhost:6379/0"), RedisStreamsBus)
    with pytest.raises(ValueError, match="unsupported"):
        create_bus("kafka://broker:9092")


async def test_memory_bus_trims_oldest_messages() -> None:
    bus = InMemoryBus(maxlen=2)
    await bus.ensure_group("t", "g")
    await bus.publish_many("t", [b"1", b"2", b"3"])
    assert bus.messages("t") == [b"2", b"3"]
    assert [d.payload for d in await bus.read_group("t", "g", "c", count=10, block_ms=0)] == [
        b"2",
        b"3",
    ]


async def test_tail_from_now_sees_only_new_messages(bus: MessageBus, topic: str) -> None:
    await bus.publish(topic, b"old")
    cursor, deliveries = await bus.tail(topic, "$", count=10, block_ms=10)
    assert deliveries == []
    await bus.publish_many(topic, [b"a", b"b"])
    cursor, deliveries = await bus.tail(topic, cursor, count=10, block_ms=10)
    assert [d.payload for d in deliveries] == [b"a", b"b"]
    assert cursor == deliveries[-1].id
    assert all(d.attempt == 1 and d.topic == topic for d in deliveries)


async def test_tail_resumes_without_gaps_or_duplicates(bus: MessageBus, topic: str) -> None:
    cursor, _ = await bus.tail(topic, "$", count=10, block_ms=10)
    await bus.publish_many(topic, [b"1", b"2", b"3"])
    cursor, first = await bus.tail(topic, cursor, count=2, block_ms=10)
    await bus.publish(topic, b"4")
    cursor, second = await bus.tail(topic, cursor, count=10, block_ms=10)
    assert [d.payload for d in first + second] == [b"1", b"2", b"3", b"4"]
    same_cursor, nothing = await bus.tail(topic, cursor, count=10, block_ms=10)
    assert nothing == []
    assert same_cursor == cursor


async def test_tail_does_not_consume_for_groups(bus: MessageBus, topic: str) -> None:
    await bus.ensure_group(topic, "g")
    cursor, _ = await bus.tail(topic, "$", count=10, block_ms=10)
    await bus.publish(topic, b"x")
    _, tailed = await bus.tail(topic, cursor, count=10, block_ms=10)
    _, tailed_again = await bus.tail(topic, cursor, count=10, block_ms=10)
    grouped = await bus.read_group(topic, "g", "c1", count=10, block_ms=10)
    assert [d.payload for d in tailed] == [d.payload for d in tailed_again] == [b"x"]
    assert [d.payload for d in grouped] == [b"x"]


async def test_tail_on_a_missing_topic_waits_and_returns_nothing(
    bus: MessageBus, topic: str
) -> None:
    cursor, deliveries = await bus.tail(topic, "$", count=10, block_ms=20)
    assert deliveries == []
    assert cursor == "0-0"
