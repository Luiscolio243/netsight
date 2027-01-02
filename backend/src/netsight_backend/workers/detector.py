"""``netsight-detector``: online anomaly detection on ``metrics.v1`` (ADR-0013).

Its own consumer group reads every metric batch, ``OnlineScorer`` (netsight_ml) scores it
with the model bundle built into the image, and every anomaly it opens or closes is
written to ``anomalies`` (``source = 'detector'``) and published on ``anomalies.v1``.

Baselines come from the database: at start-up; for series that are still cold (new
devices, history not written yet) after 15 s, then at doubling intervals up to
``rewarm_interval_s``; and for every series at each UTC midnight. On a fresh stack the
writer may still be storing the backfill when the detector starts, so the first retries
come soon. Scoring never waits for the database (ADR-0008): fits run in a
background thread and the previous baseline stays in use until the new one is ready.

Metrics:

* ``netsight_detector_inference_seconds``: features and model scoring of one batch.
* ``netsight_detector_detection_latency_seconds``: from the bus entry of the sample that
  opened an anomaly until the anomaly is stored and published.
* ``netsight_detector_cold_series``: series not scored yet.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

import asyncpg
import structlog
from prometheus_client import Counter, Gauge, Histogram
from pydantic import ValidationError

from netsight_backend.db.migrate import wait_for_database
from netsight_backend.detection.describe import kind_for, severity_for, summary
from netsight_backend.detection.store import DetectorStore, History, NewAnomaly
from netsight_backend.settings import DetectorSettings
from netsight_common.bus import MessageBus, create_bus
from netsight_common.bus.base import BusError, Delivery
from netsight_common.bus.consumer import ConsumerOptions, Rejected, StreamConsumer
from netsight_common.logs import configure_logging
from netsight_common.metrics import Metric
from netsight_common.observability import start_metrics_server
from netsight_common.runtime import install_signal_handlers
from netsight_common.schemas import AnomalyEvent, MetricBatch, Topic, decode, encode
from netsight_ml.baseline import DAY_S, HISTORY_S, SCALE_WINDOW_S, Baseline, fit_baseline
from netsight_ml.datasets import SeriesKey
from netsight_ml.families import FAMILY_OF, SCORED_METRICS, scale_floor
from netsight_ml.models import Bundle
from netsight_ml.online import OnlineScorer, Transition

log = structlog.stdlib.get_logger(__name__)

GROUP = "detector"
COLD_RETRY_FIRST_S = 15.0  # one SNMP polling interval
FRESH_S = 300.0
"""A series is fitted only if its stored history reaches this close to the fit time.
While the writer is still storing a backfill, the newest hours are missing: a baseline
would fit, but the feature window would be warmed with samples hours old."""
_LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0)

INFERENCE_SECONDS = Histogram(
    "netsight_detector_inference_seconds",
    "Feature extraction and model scoring of one metric batch",
    buckets=(0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.25, 0.5, 1.0),
)
DETECTION_LATENCY = Histogram(
    "netsight_detector_detection_latency_seconds",
    "Bus entry of the opening sample to the anomaly being stored and published",
    buckets=_LATENCY_BUCKETS,
)
ANOMALIES = Counter(
    "netsight_detector_anomalies_total", "Anomalies opened and closed", ["event", "severity"]
)
WRITE_ERRORS = Counter("netsight_detector_write_errors_total", "Failed anomaly writes")
SAMPLES = Counter("netsight_detector_samples_total", "Samples seen", ["outcome"])
COLD_SERIES = Gauge("netsight_detector_cold_series", "Series not scored yet")
SERIES = Gauge("netsight_detector_series", "Series tracked")
BASELINE_FITS = Counter("netsight_detector_baseline_fits_total", "Baseline fits", ["result"])


def _utc(epoch_s: float) -> datetime:
    return datetime.fromtimestamp(epoch_s, tz=UTC)


def fit_baselines(history: dict[SeriesKey, History], at: float) -> dict[SeriesKey, Baseline]:
    """CPU-bound: run in a thread."""
    out = {}
    for key, h in history.items():
        baseline = fit_baseline(h.t, h.x, at, floor=scale_floor(key.metric))
        if baseline is not None:
            out[key] = baseline
    return out


class Detector:
    def __init__(
        self,
        scorer: OnlineScorer,
        store: DetectorStore,
        bus: MessageBus,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._scorer = scorer
        self._store = store
        self._bus = bus
        self._clock = clock
        self._open: dict[SeriesKey, int] = {}

    @property
    def scorer(self) -> OnlineScorer:
        return self._scorer

    # -- baselines ------------------------------------------------------------------------
    async def load_baselines(self, at: float, *, only_cold: bool) -> int:
        """Fit baselines from history before ``at``; returns how many were set."""
        started = time.perf_counter()
        history = await self._store.history(
            sorted(SCORED_METRICS), end=at, history_s=HISTORY_S, raw_s=SCALE_WINDOW_S
        )
        stale = sum(1 for h in history.values() if h.t.size == 0 or h.t[-1] < at - FRESH_S)
        history = {k: h for k, h in history.items() if h.t.size and h.t[-1] >= at - FRESH_S}
        if only_cold:
            history = {
                k: h
                for k, h in history.items()
                if k not in self._scorer.series or self._scorer.series[k].baseline is None
            }
        baselines = await asyncio.to_thread(fit_baselines, history, at)
        for key, baseline in baselines.items():
            self._scorer.set_baseline(key, baseline)
            h = history[key]
            self._scorer.warm(key, h.t.tolist(), h.x.tolist())
        BASELINE_FITS.labels("fitted").inc(len(baselines))
        BASELINE_FITS.labels("insufficient_history").inc(len(history) - len(baselines))
        self._update_gauges()
        log.info(
            "baselines_loaded",
            series=len(history),
            fitted=len(baselines),
            stale=stale,
            only_cold=only_cold,
            cold=self._scorer.cold_series,
            seconds=round(time.perf_counter() - started, 2),
        )
        return len(baselines)

    async def maintain(
        self,
        stop: asyncio.Event,
        *,
        rewarm_s: float,
        refit_delay_s: float,
        first_retry_s: float = COLD_RETRY_FIRST_S,
    ) -> None:
        """Re-try cold series, first after ``first_retry_s`` and then at doubling intervals
        up to ``rewarm_s``; refit everything after each midnight."""
        last_refit_day = math.floor(self._clock() / DAY_S)
        delay = min(first_retry_s, rewarm_s)
        while not await _wait(stop, delay):
            now = self._clock()
            day = math.floor((now - refit_delay_s) / DAY_S)
            try:
                if day > last_refit_day:
                    await self.load_baselines(day * DAY_S, only_cold=False)
                    last_refit_day = day
                elif self._needs_warmup():
                    await self.load_baselines(now, only_cold=True)
            except (OSError, asyncpg.PostgresError) as exc:
                log.warning("baseline_load_failed", error=str(exc))
            delay = min(delay * 2, rewarm_s) if self._needs_warmup() else rewarm_s

    def _needs_warmup(self) -> bool:
        """Some tracked series is cold, or nothing has a baseline yet (no samples seen)."""
        series = self._scorer.series
        return self._scorer.cold_series > 0 or not any(
            s.baseline is not None for s in series.values()
        )

    # -- scoring --------------------------------------------------------------------------
    async def handle_metrics(self, deliveries: Sequence[Delivery]) -> list[Rejected]:
        rejected: list[Rejected] = []
        for delivery in deliveries:
            try:
                batch = decode(MetricBatch, delivery.payload)
            except ValidationError as exc:
                rejected.append(Rejected(delivery, f"invalid MetricBatch: {exc}"))
                continue
            samples = [
                (SeriesKey(batch.device, s.interface, s.metric), s.value)
                for s in batch.samples
                if s.metric in FAMILY_OF
            ]
            if not samples:
                continue
            result = self._scorer.score(batch.ts.timestamp(), samples)
            INFERENCE_SECONDS.observe(result.seconds)
            SAMPLES.labels("scored").inc(result.scored)
            SAMPLES.labels("cold").inc(result.cold)
            # A link going down drags its traffic down in the same poll: publish the link
            # first, so the alerter can group that traffic under the link's alert.
            for transition in sorted(result.transitions, key=_link_last):
                await self._apply(transition, delivery)
        self._update_gauges()
        return rejected

    def _update_gauges(self) -> None:
        COLD_SERIES.set(self._scorer.cold_series)
        SERIES.set(len(self._scorer.series))

    async def _apply(self, tr: Transition, delivery: Delivery) -> None:
        try:
            if tr.kind == "open":
                await self._opened(tr, delivery)
            else:
                await self._closed(tr, delivery)
        except (OSError, asyncpg.PostgresError, BusError) as exc:
            # Scoring has moved on; a lost write must not stall detection (ADR-0013). If only
            # the event was lost, the alerter finds the anomaly in the database (ADR-0014).
            WRITE_ERRORS.inc()
            log.warning("anomaly_write_failed", series=tr.key.label(), error=str(exc))

    def _event(self, tr: Transition, anomaly_id: int, delivery: Delivery, **extra: Any) -> bytes:
        key = tr.key
        return encode(
            AnomalyEvent(
                anomaly_id=anomaly_id,
                device=key.device,
                interface=key.interface,
                metric=key.metric,
                kind=kind_for(key.metric, tr.value, tr.expected),
                severity=severity_for(key.metric, tr.peak, self._scorer.threshold),
                score=round(tr.peak, 3),
                value=tr.value,
                expected=tr.expected,
                started_at=_utc(tr.opened_at),
                summary=summary(key, tr.value, tr.expected),
                sample_ingested_at=_utc(delivery.ingested_at_ms / 1000),
                **extra,
            )
        )

    async def _opened(self, tr: Transition, delivery: Delivery) -> None:
        key = tr.key
        detected_at = _utc(self._clock())
        severity = severity_for(key.metric, tr.peak, self._scorer.threshold)
        anomaly_id = await self._store.open(
            NewAnomaly(
                key=key,
                kind=kind_for(key.metric, tr.value, tr.expected),
                severity=severity,
                score=round(tr.peak, 3),
                started_at=_utc(tr.opened_at),
                detected_at=detected_at,
                summary=summary(key, tr.value, tr.expected),
                details={
                    "model": self._scorer.model,
                    "threshold": self._scorer.threshold,
                    "value": tr.value,
                    "expected": tr.expected,
                },
            )
        )
        if anomaly_id is None:
            log.warning("anomaly_device_unknown", series=key.label())
            return
        self._open[key] = anomaly_id
        await self._bus.publish(
            Topic.ANOMALIES,
            self._event(tr, anomaly_id, delivery, event="opened", detected_at=detected_at),
        )
        DETECTION_LATENCY.observe(max(0.0, self._clock() - delivery.ingested_at_ms / 1000))
        ANOMALIES.labels("opened", severity).inc()

    async def _closed(self, tr: Transition, delivery: Delivery) -> None:
        anomaly_id = self._open.pop(tr.key, None)
        if anomaly_id is None:
            return
        severity = severity_for(tr.key.metric, tr.peak, self._scorer.threshold)
        await self._store.close_anomaly(
            anomaly_id,
            ended_at=_utc(tr.at),
            score=round(tr.peak, 3),
            severity=severity,
            details={"closed_value": tr.value},
        )
        await self._bus.publish(
            Topic.ANOMALIES,
            self._event(
                tr,
                anomaly_id,
                delivery,
                event="closed",
                ended_at=_utc(tr.at),
                detected_at=_utc(self._clock()),
            ),
        )
        ANOMALIES.labels("closed", severity).inc()


def _link_last(tr: Transition) -> bool:
    """Sort key: link-state transitions first, the rest in their original order."""
    return tr.key.metric != Metric.IF_OPER_UP


async def _wait(stop: asyncio.Event, seconds: float) -> bool:
    """Sleep up to ``seconds``; ``True`` if ``stop`` was set meanwhile."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        return False
    return True


async def run(settings: DetectorSettings, stop: asyncio.Event) -> None:
    bundle = Bundle.load(settings.model_path)
    scorer = OnlineScorer(bundle, model=settings.model)
    log.info("model_loaded", path=str(settings.model_path), model=settings.model,
             threshold=scorer.threshold, created=bundle.card.get("created"))  # fmt: skip
    await wait_for_database(settings.asyncpg_dsn(), settings.db_connect_timeout_s)
    store = await DetectorStore.connect(settings.asyncpg_dsn(), pool_size=settings.db_pool_size)
    bus = create_bus(settings.bus_url)
    detector = Detector(scorer, store, bus)
    try:
        closed = await store.close_stale()
        log.info("detector_started", stale_anomalies_closed=closed)
        await detector.load_baselines(time.time(), only_cold=False)
        consumer = StreamConsumer(
            bus,
            topic=Topic.METRICS,
            group=GROUP,
            consumer=settings.consumer_name,
            handler=detector.handle_metrics,
            options=ConsumerOptions(batch_size=settings.batch_size, from_latest=True),
        )
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(consumer.run(stop))
            tasks.create_task(
                detector.maintain(
                    stop, rewarm_s=settings.rewarm_interval_s, refit_delay_s=settings.refit_delay_s
                )
            )
    finally:
        await bus.close()
        await store.close()
        log.info("detector_stopped")


def main() -> None:
    settings = DetectorSettings()
    configure_logging("detector", settings.log_level, json=settings.log_json)
    start_metrics_server(settings.metrics_port, component="detector")

    async def _main() -> None:
        stop = asyncio.Event()
        install_signal_handlers(stop)
        await run(settings, stop)

    asyncio.run(_main())


if __name__ == "__main__":
    main()
