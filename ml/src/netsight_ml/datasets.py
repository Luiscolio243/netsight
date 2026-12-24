"""Labelled synthetic datasets: what the agent would publish, plus the fault log.

The values come from the simulator's own model (``synth_np``) passed through a model of
how the agent measures them, so offline training sees what the online detector sees:

* SNMP every 15 s: link status and rates as polled; errors and discards are rates of
  integer counters (one error per 15 s is the resolution); CPU is the mean of two
  integer processor loads; memory is used/size of an integer number of KB.
* Probes every 10 s: five UDP echoes, each dropped with the device's loss rate and
  answered after ``rtt + N(0, jitter)``; the agent reports loss %, mean RTT and mean
  absolute difference of consecutive RTTs (no RTT when every echo is lost).

Known gap: the agent's traffic rate is the average over the polling interval, here it
is the instantaneous rate (the simulator integrates counters every second), so offline
traffic is slightly noisier than live traffic.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import numpy as np

from netsight_common.metrics import Metric
from netsight_common.synth import DeviceSpec, Fault, FaultKind, FaultParams, make_fleet
from netsight_common.synth.noise import hash64, stable_id
from netsight_common.synth.schedule import generate_schedule
from netsight_ml.families import SCORED_METRICS
from netsight_ml.synth_np import DeviceModelNp, Floats

DAY_S = 86_400.0
SNMP_INTERVAL_S = 15.0
PROBE_INTERVAL_S = 10.0
PROBE_COUNT = 5


@dataclass(frozen=True, slots=True, order=True)
class SeriesKey:
    device: str
    interface: str | None
    metric: str

    def label(self) -> str:
        where = f"{self.device}/{self.interface}" if self.interface else self.device
        return f"{where}:{self.metric}"


@dataclass(slots=True)
class Series:
    key: SeriesKey
    t: Floats
    """Epoch seconds, increasing."""
    x: Floats
    interval_s: float


@dataclass(frozen=True, slots=True)
class SplitSpec:
    """One dataset: its seeds, its fault parameters and its time span."""

    name: str
    fault_seed: int
    fleet_seed: int
    start: datetime
    """Start of the warm-up (UTC midnight)."""
    warmup_days: int
    days: int
    """Scored days after the warm-up."""
    params: FaultParams
    devices: int = 10

    @property
    def start_s(self) -> float:
        return self.start.timestamp()

    @property
    def scored_start_s(self) -> float:
        return self.start_s + self.warmup_days * DAY_S

    @property
    def end_s(self) -> float:
        return self.scored_start_s + self.days * DAY_S


@dataclass(slots=True)
class Dataset:
    spec: SplitSpec
    fleet: list[DeviceSpec]
    series: list[Series]
    faults: list[Fault]
    meta: dict[str, float] = field(default_factory=dict)

    @property
    def scored_faults(self) -> list[Fault]:
        return [f for f in self.faults if self.spec.scored_start_s <= f.start < self.spec.end_s]


_TRAIN_PARAMS = FaultParams(per_device_per_day=2.0, magnitude=(0.5, 1.0))
_TEST_PARAMS = FaultParams(
    per_device_per_day=4.0,  # about half start inside the 08-20 h window
    magnitude=(0.3, 0.9),
    start_hours=(8.0, 20.0),
    durations_s={
        FaultKind.LINK_DOWN: (60.0, 1200.0),
        FaultKind.FLAPPING: (120.0, 1200.0),
        FaultKind.SATURATION: (180.0, 2400.0),
        FaultKind.PACKET_LOSS: (120.0, 1200.0),
        FaultKind.DEGRADATION: (1200.0, 9000.0),
    },
)

SPLITS: dict[str, SplitSpec] = {
    "train": SplitSpec(
        name="train",
        fault_seed=1001,
        fleet_seed=11,
        start=datetime(2026, 1, 5, tzinfo=UTC),
        warmup_days=2,
        days=7,
        params=_TRAIN_PARAMS,
    ),
    "validation": SplitSpec(
        name="validation",
        fault_seed=2002,
        fleet_seed=12,
        start=datetime(2026, 2, 2, tzinfo=UTC),
        warmup_days=2,
        days=5,
        params=_TRAIN_PARAMS,
    ),
    "test": SplitSpec(
        name="test",
        fault_seed=3003,
        fleet_seed=13,
        start=datetime(2026, 3, 2, tzinfo=UTC),
        warmup_days=2,
        days=7,
        params=_TEST_PARAMS,
    ),
}
"""Train and validation share fault parameters (validation only picks thresholds); the
test set has other seeds, another fleet, weaker faults, other durations and peak-hour
starts, so no model is evaluated on the pattern it was fitted on."""


def _rng(*parts: int) -> np.random.Generator:
    return np.random.default_rng(hash64(*parts) & 0xFFFF_FFFF_FFFF)


def _counter_rate(rate: Floats, interval_s: float, rng: np.random.Generator) -> Floats:
    """Rate measured from an integer counter integrated at ``rate``: the first poll has
    no previous read, so the result is one element shorter."""
    counter = np.floor(rng.random() + np.cumsum(rate * interval_s))
    return np.diff(counter) / interval_s


def _probe(
    rtt: Floats, jitter: Floats, loss: Floats, rng: np.random.Generator
) -> tuple[Floats, Floats, Floats]:
    """Loss %, mean RTT and jitter of five echoes per run (NaN when undefined)."""
    n = rtt.shape[0]
    received = rng.random((n, PROBE_COUNT)) * 100.0 >= loss[:, None]
    rtts = np.maximum(0.0, rtt[:, None] + rng.standard_normal((n, PROBE_COUNT)) * jitter[:, None])
    count = received.sum(axis=1)
    loss_pct = 100.0 * (PROBE_COUNT - count) / PROBE_COUNT
    with np.errstate(invalid="ignore", divide="ignore"):
        mean_rtt = np.where(received, rtts, 0.0).sum(axis=1) / count
        # Previous received echo of every echo, by sequence number.
        index = np.where(received, np.arange(PROBE_COUNT), -1)
        last = np.maximum.accumulate(index, axis=1)
        previous = np.concatenate([np.full((n, 1), -1), last[:, :-1]], axis=1)
        pairs = received & (previous >= 0)
        before = np.take_along_axis(rtts, np.maximum(previous, 0), axis=1)
        diffs = np.where(pairs, np.abs(rtts - before), 0.0).sum(axis=1)
        jitter_ms = diffs / pairs.sum(axis=1)
    return loss_pct, np.where(count > 0, mean_rtt, np.nan), jitter_ms


def device_series(
    spec: DeviceSpec, *, seed: int, faults: Sequence[Fault], start: float, end: float
) -> list[Series]:
    model = DeviceModelNp(spec, seed=seed)
    rng = _rng(seed, stable_id(spec.name))
    t = start + SNMP_INTERVAL_S * np.arange(int((end - start) // SNMP_INTERVAL_S))
    state = model.states(t, faults)
    out: list[Series] = []

    def add(
        metric: str,
        times: Floats,
        values: Floats,
        interface: str | None = None,
        interval: float = SNMP_INTERVAL_S,
    ) -> None:
        if metric not in SCORED_METRICS:
            return
        keep = ~np.isnan(values)
        out.append(
            Series(SeriesKey(spec.name, interface, metric), times[keep], values[keep], interval)
        )

    t_rates = t[1:]
    for iface in spec.interfaces:
        arrays = state.interfaces[iface.name]
        add(Metric.IF_OPER_UP, t, arrays.oper_up.astype(np.float64), iface.name)
        add(Metric.IF_IN_BPS, t, arrays.in_bps, iface.name)
        add(Metric.IF_OUT_BPS, t, arrays.out_bps, iface.name)
        add(
            Metric.IF_IN_ERRORS_PS,
            t_rates,
            _counter_rate(arrays.in_errors_ps, SNMP_INTERVAL_S, rng),
            iface.name,
        )
        add(
            Metric.IF_OUT_DISCARDS_PS,
            t_rates,
            _counter_rate(arrays.out_discards_ps, SNMP_INTERVAL_S, rng),
            iface.name,
        )
    loads = np.round(np.clip(state.cpu_pct[:, None] + np.array([-1.0, 1.0]), 0.0, 100.0))
    add(Metric.CPU_PCT, t, loads.mean(axis=1))
    used = np.round(spec.mem_total_kb * state.mem_used_pct / 100.0)
    add(Metric.MEM_USED_PCT, t, 100.0 * used / spec.mem_total_kb)

    t_probe = start + PROBE_INTERVAL_S * np.arange(int((end - start) // PROBE_INTERVAL_S))
    probe = model.states(t_probe, faults)
    loss, rtt, jitter = _probe(probe.rtt_ms, probe.jitter_ms, probe.loss_pct, rng)
    add(Metric.PROBE_LOSS_PCT, t_probe, loss, interval=PROBE_INTERVAL_S)
    add(Metric.PROBE_RTT_MS, t_probe, rtt, interval=PROBE_INTERVAL_S)
    add(Metric.PROBE_JITTER_MS, t_probe, jitter, interval=PROBE_INTERVAL_S)
    return out


def fleet_and_faults(spec: SplitSpec) -> tuple[list[DeviceSpec], list[Fault]]:
    fleet = make_fleet(spec.devices, seed=spec.fleet_seed)
    faults = generate_schedule(
        fleet,
        seed=spec.fault_seed,
        start=spec.start_s,
        end=spec.end_s,
        params=spec.params,
        source="dataset",
    )
    return fleet, faults


def device_dataset(spec: SplitSpec, index: int) -> tuple[DeviceSpec, list[Series], list[Fault]]:
    """One device of a split (what a worker process generates on its own)."""
    fleet, faults = fleet_and_faults(spec)
    device = fleet[index]
    mine = [f for f in faults if f.device == device.name]
    series = device_series(
        device, seed=spec.fault_seed, faults=mine, start=spec.start_s, end=spec.end_s
    )
    return device, series, mine


def generate(spec: SplitSpec) -> Dataset:
    """Deterministic for a given spec (and the same NumPy version)."""
    fleet, faults = fleet_and_faults(spec)
    series: list[Series] = []
    for index in range(len(fleet)):
        series.extend(device_dataset(spec, index)[1])
    points = float(sum(s.t.shape[0] for s in series))
    return Dataset(spec=spec, fleet=fleet, series=series, faults=faults, meta={"points": points})
