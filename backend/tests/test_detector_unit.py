"""Online detector worker, without a database: fake store, in-memory bus, a tiny model."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import numpy as np
import pytest

from netsight_backend.detection.describe import (
    KIND_HIGH,
    KIND_LINK,
    KIND_LOW,
    format_value,
    kind_for,
    severity_for,
    summary,
)
from netsight_backend.detection.store import History, NewAnomaly
from netsight_backend.workers import detector as detector_module
from netsight_backend.workers.detector import Detector, _link_last, _wait, fit_baselines
from netsight_common.bus import InMemoryBus
from netsight_common.bus.base import Delivery
from netsight_common.schemas import AnomalyEvent, MetricBatch, Sample, Topic, decode, encode
from netsight_ml.baseline import DAY_S
from netsight_ml.datasets import SeriesKey
from netsight_ml.families import DEVICE_FAMILIES, Family
from netsight_ml.features import Z_ROLL, baseline_track, batch_features
from netsight_ml.models import BUNDLE_FORMAT, Bundle, Calibrator, fit_forest, forest_scores
from netsight_ml.online import OnlineScorer, Transition

START = 1_767_225_600.0  # 2026-01-01 00:00 UTC


async def until(condition: Any, timeout_s: float = 10.0) -> None:
    """Yield to the loop until ``condition()`` holds. Fitting a baseline takes a real
    0.1-0.3 s, so a fixed sleep races it on a busy machine."""
    deadline = asyncio.get_running_loop().time() + timeout_s
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "condition not met in time"
        await asyncio.sleep(0.01)


CPU = SeriesKey("r1", None, "cpu_pct")


def cpu_series(days: float = 3.5) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(5)
    t = START + 15.0 * np.arange(int(days * DAY_S / 15))
    hour = (t % DAY_S) / 3600.0
    return t, 30.0 + 10.0 * np.cos(2 * np.pi * (hour - 14) / 24) + rng.normal(0, 1.0, t.size)


@pytest.fixture(scope="module")
def bundle() -> Bundle:
    t, x = cpu_series()
    track = baseline_track(t, x, [START + 2 * DAY_S], floor=0.5, interval_s=15)
    features, valid = batch_features(x, track, 0.5)
    rows = features[valid]
    forest = fit_forest(rows, seed=3)
    return Bundle(
        forests=dict.fromkeys(DEVICE_FAMILIES, forest),
        calibrators={
            "iforest": {"cpu_pct": Calibrator.fit(forest_scores(forest, Family.CPU_MEM, rows))},
            "stl": {"cpu_pct": Calibrator.fit(np.abs(rows[:, 0]))},
            "zscore": {"cpu_pct": Calibrator.fit(np.abs(rows[:, Z_ROLL]))},
        },
        # Calibrated on ~8k rows (rarity tops out near 3.9): 3.6 is one false alarm in ~4k.
        thresholds={"iforest": 3.6, "stl": 3.6, "zscore": 3.6},
        card={"format": BUNDLE_FORMAT},
    )


class FakeStore:
    def __init__(self, history: dict[SeriesKey, History] | None = None) -> None:
        self.opened: list[NewAnomaly] = []
        self.closed: list[tuple[int, dict[str, Any]]] = []
        self._history = history or {}
        self.fail = False

    async def history(
        self, metrics: list[str], *, end: float, history_s: float, raw_s: float
    ) -> dict[SeriesKey, History]:
        assert "cpu_pct" in metrics
        assert history_s > raw_s
        return {k: History(h.t[h.t < end], h.x[h.t < end]) for k, h in self._history.items()}

    async def open(self, anomaly: NewAnomaly) -> int | None:
        if self.fail:
            raise OSError("database down")
        if anomaly.key.device == "unknown":
            return None
        self.opened.append(anomaly)
        return len(self.opened)

    async def close_anomaly(self, anomaly_id: int, **kwargs: Any) -> None:
        self.closed.append((anomaly_id, kwargs))


def _delivery(batch: MetricBatch, n: int, at: float) -> Delivery:
    return Delivery(
        id=f"{n}-0",
        topic=Topic.METRICS,
        payload=encode(batch),
        attempt=1,
        ingested_at_ms=int(at * 1000),
    )


def _cpu(t: float, value: float, device: str = "r1") -> MetricBatch:
    return MetricBatch(
        device=device,
        ts=datetime.fromtimestamp(t, tz=UTC),
        source="snmp",
        agent="edge",
        samples=(Sample(metric="cpu_pct", value=value), Sample(metric="snmp_up", value=1.0)),
    )


async def _detector(
    bundle: Bundle,
) -> tuple[Detector, FakeStore, InMemoryBus, np.ndarray, np.ndarray]:
    t, x = cpu_series()
    history = {CPU: History(t, x)}
    store = FakeStore(history)
    bus = InMemoryBus()
    await bus.ensure_group(Topic.ANOMALIES, "test")
    at = START + 2 * DAY_S + 3600
    detector = Detector(OnlineScorer(bundle), store, bus, clock=lambda: at)  # type: ignore[arg-type]
    assert await detector.load_baselines(at, only_cold=False) == 1
    assert detector.scorer.cold_series == 0  # window filled from history
    return detector, store, bus, t[t >= at], x[t >= at]


def test_a_real_spike_is_still_high_after_an_impossible_sample() -> None:
    """One false rate used to lift the expected errors to 102/s, so a real spike of 3/s
    became "below normal" and its alert was silenced (``sin-avisos-por-mejoras``)."""
    key = SeriesKey("r1", "Gi0/1", "if_in_errors_ps")
    at = START + 3 * DAY_S
    t = START + 15.0 * np.arange(int(3 * DAY_S / 15))
    x = np.random.default_rng(3).poisson(0.75, t.size) / 15.0
    x[np.searchsorted(t, at - 5 * 3600.0)] = 201_465.0
    baseline = fit_baselines({key: History(t, x)}, at)[key]
    for hour in range(24):
        expected = float(baseline.expected(np.array([at + 3600.0 * hour + 450.0]))[0])
        assert kind_for(key.metric, 3.0, expected) == KIND_HIGH
        assert expected == pytest.approx(0.05, abs=0.1)


async def test_a_spike_opens_and_closes_one_anomaly(bundle: Bundle) -> None:
    detector, store, bus, times, normal = await _detector(bundle)
    values = normal[:60].copy()
    values[10:30] = 95.0
    for i, (ti, value) in enumerate(zip(times[:60], values, strict=True)):
        rejected = await detector.handle_metrics([_delivery(_cpu(float(ti), value), i, ti)])
        assert rejected == []
    # The spike opens one anomaly; window features can echo for up to 20 samples after
    # it ends (inside the 5-minute tolerance), which may open one short follow-up.
    assert 1 <= len(store.opened) <= 2
    assert all(a.started_at.timestamp() <= times[30 + 20] for a in store.opened)
    anomaly = store.opened[0]
    assert anomaly.kind == KIND_HIGH
    assert anomaly.started_at.timestamp() == times[11]
    assert anomaly.summary.startswith("CPU por encima de lo normal: 95.0 %")
    assert anomaly.external_id == f"r1:cpu_pct@{int(times[11] * 1000)}"
    assert [c[0] for c in store.closed] == list(range(1, len(store.opened) + 1))
    events = [
        decode(AnomalyEvent, d.payload)
        for d in await bus.read_group(Topic.ANOMALIES, "test", "c", count=10, block_ms=10)
    ]
    assert [e.event for e in events] == ["opened", "closed"] * len(store.opened)
    assert events[0].anomaly_id == 1
    assert events[0].sample_ingested_at.timestamp() == pytest.approx(times[11])
    assert events[1].ended_at is not None


async def test_bad_payloads_and_failed_writes_do_not_stop_scoring(bundle: Bundle) -> None:
    detector, store, _, times, _ = await _detector(bundle)
    junk = Delivery(id="0-1", topic=Topic.METRICS, payload=b"{}", attempt=1, ingested_at_ms=0)
    assert len(await detector.handle_metrics([junk])) == 1
    store.fail = True
    for i, ti in enumerate(times[:5]):
        await detector.handle_metrics([_delivery(_cpu(float(ti), 99.0), i, ti)])
    assert store.opened == []
    store.fail = False
    unknown = _cpu(float(times[6]), 99.0, device="unknown")
    assert await detector.handle_metrics([_delivery(unknown, 7, times[6])]) == []


async def test_maintain_retries_cold_series_and_refits_after_midnight(bundle: Bundle) -> None:
    t, x = cpu_series()
    store = FakeStore({CPU: History(t, x)})
    now = [START + 2 * DAY_S + 3600]
    detector = Detector(OnlineScorer(bundle), store, InMemoryBus(), clock=lambda: now[0])  # type: ignore[arg-type]
    detector.scorer.state(CPU)  # known but cold
    stop = asyncio.Event()
    task = asyncio.create_task(detector.maintain(stop, rewarm_s=0.01, refit_delay_s=60))
    await until(lambda: detector.scorer.series[CPU].baseline is not None)
    first = detector.scorer.series[CPU].baseline
    assert first is not None
    now[0] = START + 3 * DAY_S + 120  # past midnight and the refit delay

    def refitted() -> bool:
        baseline = detector.scorer.series[CPU].baseline
        return baseline is not None and baseline.fitted_at == START + 3 * DAY_S

    await until(refitted)
    stop.set()
    await task
    baseline = detector.scorer.series[CPU].baseline
    assert baseline is not None
    assert baseline.fitted_at > first.fitted_at


async def test_cold_start_retries_soon_then_backs_off(
    bundle: Bundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    t, x = cpu_series()
    store = FakeStore()  # the writer has not stored the backfill yet
    now = [START + 2 * DAY_S + 3600]
    detector = Detector(OnlineScorer(bundle), store, InMemoryBus(), clock=lambda: now[0])  # type: ignore[arg-type]
    calls = 0
    load = detector.load_baselines

    async def counting(at: float, *, only_cold: bool) -> int:
        nonlocal calls
        calls += 1
        if calls == 3:
            store._history = {CPU: History(t, x)}  # backfill now in the database
        return await load(at, only_cold=only_cold)

    # The delays the worker asks for, not wall-clock gaps (timer resolution, load).
    waits: list[float] = []

    async def recording(stop: asyncio.Event, seconds: float) -> bool:
        waits.append(seconds)
        return await _wait(stop, 0.001)

    detector.load_baselines = counting  # type: ignore[method-assign]
    monkeypatch.setattr(detector_module, "_wait", recording)
    stop = asyncio.Event()
    task = asyncio.create_task(
        detector.maintain(stop, rewarm_s=10.0, refit_delay_s=60, first_retry_s=0.02)
    )
    await until(lambda: len(waits) >= 4)
    stop.set()
    await task
    # Cold: 0.02 s, then doubling; warm after the third try: back to rewarm_s.
    assert waits[:4] == [0.02, 0.04, 0.08, 10.0]
    assert calls >= 3
    assert detector.scorer.series[CPU].baseline is not None


async def test_history_still_being_written_is_not_fitted(bundle: Bundle) -> None:
    t, x = cpu_series()
    at = START + 2 * DAY_S + 3600
    behind = t < at - 3600  # the writer is an hour behind
    store = FakeStore({CPU: History(t[behind], x[behind])})
    detector = Detector(OnlineScorer(bundle), store, InMemoryBus(), clock=lambda: at)  # type: ignore[arg-type]
    assert await detector.load_baselines(at, only_cold=False) == 0
    store._history = {CPU: History(t, x)}  # caught up
    assert await detector.load_baselines(at, only_cold=True) == 1
    assert detector.scorer.cold_series == 0


def test_link_transitions_go_first_within_a_poll() -> None:
    def tr(interface: str | None, metric: str) -> Transition:
        return Transition(SeriesKey("r1", interface, metric), "open", 0.0, 0.0, 0.0, 1.0, 5.0, 5.0)

    poll = [
        tr("Gi0/1", "if_in_bps"),
        tr(None, "cpu_pct"),
        tr("Gi0/1", "if_oper_up"),
        tr("Gi0/1", "if_out_bps"),
        tr("Gi0/2", "if_oper_up"),
    ]
    ordered = [(x.key.interface, x.key.metric) for x in sorted(poll, key=_link_last)]
    assert ordered == [
        ("Gi0/1", "if_oper_up"),
        ("Gi0/2", "if_oper_up"),
        ("Gi0/1", "if_in_bps"),
        (None, "cpu_pct"),
        ("Gi0/1", "if_out_bps"),
    ]


async def test_wait_returns_early_on_stop() -> None:
    stop = asyncio.Event()
    stop.set()
    assert await _wait(stop, 5.0)
    assert not await _wait(asyncio.Event(), 0.001)


def test_fit_baselines_skips_short_history() -> None:
    t, x = cpu_series()
    short = SeriesKey("r1", None, "mem_used_pct")
    fitted = fit_baselines(
        {CPU: History(t, x), short: History(t[-100:], x[-100:])}, START + 3 * DAY_S
    )
    assert list(fitted) == [CPU]


def test_descriptions_are_in_spanish() -> None:
    link = SeriesKey("r1", "Gi0/1", "if_oper_up")
    assert kind_for("if_oper_up", 0.0, 1.0) == KIND_LINK
    assert kind_for("cpu_pct", 10.0, 30.0) == KIND_LOW
    assert summary(link, 0.0, 1.0) == "Enlace Gi0/1 caído: su estado cambió de forma anómala"
    assert summary(link, 1.0, 1.0).startswith("Enlace Gi0/1 intermitente")
    traffic = SeriesKey("r1", "Te0/0/1", "if_in_bps")
    assert summary(traffic, 9.4e9, 3.1e9) == (
        "Tráfico de entrada en Te0/0/1 por encima de lo normal: 9.4 Gbps frente a 3.1 Gbps esperado"
    )
    assert format_value("if_out_bps", 1234.0) == "1.2 kbps"
    assert format_value("if_out_bps", 12.0) == "12 bps"
    assert format_value("probe_rtt_ms", 2.25) == "2.2 ms"
    assert format_value("if_in_errors_ps", 0.5) == "0.50/s"
    assert format_value("uptime_s", 3.0) == "3.00"
    assert severity_for("if_oper_up", 0.0, 5.0) == "critical"
    assert severity_for("cpu_pct", 6.6, 5.0) == "critical"
    assert severity_for("cpu_pct", 5.2, 5.0) == "warning"
