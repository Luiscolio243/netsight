"""``netsight-writer``: consumes the ingestion topics and writes them to TimescaleDB.

Latency metrics (docs/architecture.md, "Timestamps"):

* ``netsight_writer_ingest_latency_seconds``: from the message entering the bus (stream
  entry id, broker clock) until its samples are committed. This is the pipeline latency
  reported by the ingestion benchmark.
* ``netsight_writer_sample_age_seconds``: from collection (``MetricBatch.ts``, agent
  clock) until commit. Includes the polling interval and agent buffering.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence

import structlog
from prometheus_client import Counter, Histogram
from pydantic import ValidationError

from netsight_backend.db.migrate import wait_for_database
from netsight_backend.ingest.store import IngestStore
from netsight_backend.settings import WriterSettings
from netsight_common.bus import MessageBus, create_bus
from netsight_common.bus.base import Delivery
from netsight_common.bus.consumer import ConsumerOptions, Rejected, StreamConsumer
from netsight_common.logs import configure_logging
from netsight_common.observability import start_metrics_server
from netsight_common.runtime import install_signal_handlers
from netsight_common.schemas import DeviceInventory, MetricBatch, SyslogBatch, Topic, decode

log = structlog.stdlib.get_logger(__name__)

GROUP = "writer"
# Fine-grained below 2 s so the benchmark can report p95 with useful resolution.
_LATENCY_BUCKETS = (
    0.005,
    0.01,
    0.02,
    0.035,
    0.05,
    0.075,
    0.1,
    0.15,
    0.2,
    0.3,
    0.5,
    0.75,
    1.0,
    1.5,
    2.0,
    3.0,
    5.0,
    10.0,
    30.0,
    60.0,
)

ROWS = Counter("netsight_writer_rows_total", "Rows written", ["table", "result"])
WRITE_SECONDS = Histogram(
    "netsight_writer_write_seconds",
    "Time spent in one database write",
    ["table"],
    buckets=_LATENCY_BUCKETS,
)
INGEST_LATENCY = Histogram(
    "netsight_writer_ingest_latency_seconds",
    "Bus entry to database commit, per message",
    ["topic"],
    buckets=_LATENCY_BUCKETS,
)
SAMPLE_AGE = Histogram(
    "netsight_writer_sample_age_seconds",
    "Collection timestamp to database commit, per metric batch",
    buckets=(0.5, 1, 2.5, 5, 10, 15, 30, 60, 120, 300, 900, 3600),
)


def _decode_all[M: (MetricBatch, DeviceInventory, SyslogBatch)](
    model: type[M], deliveries: Sequence[Delivery]
) -> tuple[list[tuple[Delivery, M]], list[Rejected]]:
    good: list[tuple[Delivery, M]] = []
    rejected: list[Rejected] = []
    for delivery in deliveries:
        try:
            good.append((delivery, decode(model, delivery.payload)))
        except ValidationError as exc:
            rejected.append(Rejected(delivery, f"invalid {model.__name__}: {exc}"))
    return good, rejected


def _observe_latency(topic: str, deliveries: Sequence[Delivery]) -> None:
    now_ms = time.time() * 1000
    histogram = INGEST_LATENCY.labels(topic)
    for delivery in deliveries:
        histogram.observe(max(0.0, (now_ms - delivery.ingested_at_ms) / 1000))


class IngestWriter:
    def __init__(self, store: IngestStore) -> None:
        self._store = store

    async def handle_metrics(self, deliveries: Sequence[Delivery]) -> list[Rejected]:
        decoded, rejected = _decode_all(MetricBatch, deliveries)
        batches = [batch for _, batch in decoded]
        started = time.perf_counter()
        result = await self._store.write_metrics(batches)
        WRITE_SECONDS.labels("samples").observe(time.perf_counter() - started)
        ROWS.labels("samples", "inserted").inc(result.inserted)
        ROWS.labels("samples", "duplicate").inc(result.rows - result.inserted)
        _observe_latency(Topic.METRICS, [d for d, _ in decoded])
        now = time.time()
        for batch in batches:
            SAMPLE_AGE.observe(max(0.0, now - batch.ts.timestamp()))
        return rejected

    async def handle_inventory(self, deliveries: Sequence[Delivery]) -> list[Rejected]:
        decoded, rejected = _decode_all(DeviceInventory, deliveries)
        started = time.perf_counter()
        for _, inventory in decoded:
            await self._store.write_inventory(inventory)
        WRITE_SECONDS.labels("inventory").observe(time.perf_counter() - started)
        ROWS.labels("devices", "upserted").inc(len(decoded))
        _observe_latency(Topic.INVENTORY, [d for d, _ in decoded])
        return rejected

    async def handle_syslog(self, deliveries: Sequence[Delivery]) -> list[Rejected]:
        decoded, rejected = _decode_all(SyslogBatch, deliveries)
        events = [(batch.agent, event) for _, batch in decoded for event in batch.events]
        started = time.perf_counter()
        inserted = await self._store.write_syslog(events)
        WRITE_SECONDS.labels("syslog_events").observe(time.perf_counter() - started)
        ROWS.labels("syslog_events", "inserted").inc(inserted)
        ROWS.labels("syslog_events", "duplicate").inc(len(events) - inserted)
        _observe_latency(Topic.SYSLOG, [d for d, _ in decoded])
        return rejected

    def consumers(
        self, bus: MessageBus, *, consumer: str, options: ConsumerOptions
    ) -> list[StreamConsumer]:
        handlers = {
            Topic.METRICS: self.handle_metrics,
            Topic.INVENTORY: self.handle_inventory,
            Topic.SYSLOG: self.handle_syslog,
        }
        return [
            StreamConsumer(
                bus, topic=topic, group=GROUP, consumer=consumer, handler=handler, options=options
            )
            for topic, handler in handlers.items()
        ]


async def run(settings: WriterSettings, stop: asyncio.Event) -> None:
    await wait_for_database(settings.asyncpg_dsn(), settings.db_connect_timeout_s)
    store = await IngestStore.connect(settings.asyncpg_dsn(), pool_size=settings.db_pool_size)
    bus = create_bus(settings.bus_url)
    writer = IngestWriter(store)
    options = ConsumerOptions(batch_size=settings.batch_size)
    log.info("writer_started", consumer=settings.consumer_name, batch_size=settings.batch_size)
    try:
        async with asyncio.TaskGroup() as tasks:
            for consumer in writer.consumers(bus, consumer=settings.consumer_name, options=options):
                tasks.create_task(consumer.run(stop))
    finally:
        await bus.close()
        await store.close()
        log.info("writer_stopped")


def main() -> None:
    settings = WriterSettings()
    configure_logging("writer", settings.log_level, json=settings.log_json)
    start_metrics_server(settings.metrics_port, component="writer")

    async def _main() -> None:
        stop = asyncio.Event()
        install_signal_handlers(stop)
        await run(settings, stop)

    asyncio.run(_main())


if __name__ == "__main__":
    main()
