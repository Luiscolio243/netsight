from __future__ import annotations

import asyncio
from collections.abc import Sequence

from netsight_common.bus import ConsumerOptions, Delivery, InMemoryBus, Rejected, StreamConsumer
from netsight_common.bus.base import BusError
from netsight_common.schemas import DeadLetter, decode

FAST = ConsumerOptions(
    batch_size=10,
    block_ms=10,
    claim_idle_ms=0,
    claim_interval_s=0.0,
    max_attempts=3,
    retry_backoff_s=0.0,
)


class Recorder:
    def __init__(self, *, fail_times: int = 0, reject: Sequence[bytes] = ()) -> None:
        self.calls: list[list[bytes]] = []
        self._fail_times = fail_times
        self._reject = set(reject)

    async def __call__(self, deliveries: Sequence[Delivery]) -> Sequence[Rejected]:
        self.calls.append([d.payload for d in deliveries])
        if self._fail_times > 0:
            self._fail_times -= 1
            raise RuntimeError("transient failure")
        return [Rejected(d, "invalid payload") for d in deliveries if d.payload in self._reject]


async def _consumer(bus: InMemoryBus, handler: Recorder) -> StreamConsumer:
    await bus.ensure_group("t", "g")
    return StreamConsumer(bus, topic="t", group="g", consumer="c1", handler=handler, options=FAST)


async def test_successful_batches_are_acked() -> None:
    bus = InMemoryBus()
    handler = Recorder()
    consumer = await _consumer(bus, handler)
    await bus.publish_many("t", [b"a", b"b"])

    deliveries = await bus.read_group("t", "g", "c1", count=10, block_ms=0)
    assert await consumer.process(deliveries)

    assert handler.calls == [[b"a", b"b"]]
    assert bus.pending_count("t", "g") == 0


async def test_failed_batches_stay_pending_and_are_retried() -> None:
    bus = InMemoryBus()
    handler = Recorder(fail_times=1)
    consumer = await _consumer(bus, handler)
    await bus.publish("t", b"a")

    deliveries = await bus.read_group("t", "g", "c1", count=10, block_ms=0)
    assert not await consumer.process(deliveries)
    assert bus.pending_count("t", "g") == 1

    retried = await bus.claim_stale("t", "g", "c1", min_idle_ms=0, count=10)
    assert retried[0].attempt == 2
    assert await consumer.process(retried)
    assert bus.pending_count("t", "g") == 0


async def test_rejected_messages_go_to_the_dead_letter_topic() -> None:
    bus = InMemoryBus()
    consumer = await _consumer(bus, Recorder(reject=[b"bad"]))
    await bus.publish_many("t", [b"good", b"bad"])

    assert await consumer.process(await bus.read_group("t", "g", "c1", count=10, block_ms=0))

    letters = [decode(DeadLetter, raw) for raw in bus.messages("t.dlq")]
    assert [(dl.payload, dl.reason, dl.group) for dl in letters] == [
        ("bad", "invalid payload", "g")
    ]
    assert bus.pending_count("t", "g") == 0


async def test_messages_exceeding_max_attempts_are_dead_lettered_without_handling() -> None:
    bus = InMemoryBus()
    handler = Recorder(fail_times=100)
    consumer = await _consumer(bus, handler)
    await bus.publish("t", b"poison")

    deliveries = await bus.read_group("t", "g", "c1", count=10, block_ms=0)
    for _ in range(FAST.max_attempts):
        await consumer.process(deliveries)
        deliveries = await bus.claim_stale("t", "g", "c1", min_idle_ms=0, count=10)

    assert deliveries[0].attempt == FAST.max_attempts + 1
    calls_before = len(handler.calls)
    assert await consumer.process(deliveries)
    assert len(handler.calls) == calls_before
    assert len(bus.messages("t.dlq")) == 1
    assert bus.pending_count("t", "g") == 0


async def test_run_loop_consumes_until_stopped() -> None:
    bus = InMemoryBus()
    handler = Recorder()
    consumer = await _consumer(bus, handler)
    stop = asyncio.Event()
    task = asyncio.create_task(consumer.run(stop))
    await bus.publish_many("t", [b"1", b"2", b"3"])

    for _ in range(100):
        if sum(len(c) for c in handler.calls) == 3:
            break
        await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, timeout=2)

    assert [p for call in handler.calls for p in call] == [b"1", b"2", b"3"]
    assert bus.pending_count("t", "g") == 0


class StartingBus(InMemoryBus):
    """Refuses the first calls, like a broker that is still starting."""

    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    async def ensure_group(self, topic: str, group: str, *, from_latest: bool = False) -> None:
        if self.failures > 0:
            self.failures -= 1
            raise BusError("connection refused")
        await super().ensure_group(topic, group, from_latest=from_latest)


async def test_run_waits_for_the_broker() -> None:
    bus = StartingBus(failures=2)
    handler = Recorder()
    await bus.publish("t", b"m")
    consumer = StreamConsumer(
        bus, topic="t", group="g", consumer="c1", handler=handler, options=FAST
    )
    stop = asyncio.Event()
    task = asyncio.create_task(consumer.run(stop))
    for _ in range(100):
        if handler.calls:
            break
        await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert bus.failures == 0
    assert handler.calls == [[b"m"]]
