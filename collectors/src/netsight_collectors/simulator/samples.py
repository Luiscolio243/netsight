"""Direct mode: the samples an agent would publish, computed straight from the model.

``state_to_samples`` gives the model's exact values (load tests, where the bottleneck
under test is the pipeline). ``AgentMeasurement`` adds the agent's measurement noise and
is used for the history backfill, so the baselines the detector fits on that history
have the same noise as the live data it then scores.
"""

from __future__ import annotations

import math
import random

from netsight_collectors.agent.probes import ProbeResult
from netsight_common.metrics import Metric
from netsight_common.schemas import Sample
from netsight_common.synth import DeviceSpec, DeviceState

PROBE_COUNT = 5
"""Echoes per probe run, as in ``deploy/config/agent.sim.yaml``."""
_COUNTER_METRICS = frozenset(
    {
        Metric.IF_IN_ERRORS_PS,
        Metric.IF_OUT_ERRORS_PS,
        Metric.IF_IN_DISCARDS_PS,
        Metric.IF_OUT_DISCARDS_PS,
    }
)


def state_to_samples(spec: DeviceSpec, state: DeviceState, *, probes: bool = True) -> list[Sample]:
    samples = [
        Sample(metric=Metric.SNMP_UP, value=1.0),
        Sample(metric=Metric.CPU_PCT, value=round(state.cpu_pct, 2)),
        Sample(metric=Metric.MEM_USED_PCT, value=round(state.mem_used_pct, 2)),
    ]
    for iface_spec in spec.interfaces:
        name = iface_spec.name
        iface = state.interfaces[name]
        speed = iface_spec.speed_bps
        samples.extend(
            [
                Sample(
                    metric=Metric.IF_OPER_UP, value=1.0 if iface.oper_up else 0.0, interface=name
                ),
                Sample(metric=Metric.IF_IN_BPS, value=round(iface.in_bps, 1), interface=name),
                Sample(metric=Metric.IF_OUT_BPS, value=round(iface.out_bps, 1), interface=name),
                Sample(
                    metric=Metric.IF_IN_UTIL_PCT,
                    value=round(100.0 * iface.in_bps / speed, 3),
                    interface=name,
                ),
                Sample(
                    metric=Metric.IF_OUT_UTIL_PCT,
                    value=round(100.0 * iface.out_bps / speed, 3),
                    interface=name,
                ),
                Sample(
                    metric=Metric.IF_IN_ERRORS_PS,
                    value=round(iface.in_errors_ps, 4),
                    interface=name,
                ),
                Sample(
                    metric=Metric.IF_OUT_ERRORS_PS,
                    value=round(iface.out_errors_ps, 4),
                    interface=name,
                ),
                Sample(
                    metric=Metric.IF_IN_DISCARDS_PS,
                    value=round(iface.in_discards_ps, 4),
                    interface=name,
                ),
                Sample(
                    metric=Metric.IF_OUT_DISCARDS_PS,
                    value=round(iface.out_discards_ps, 4),
                    interface=name,
                ),
            ]
        )
    if probes:
        samples.append(Sample(metric=Metric.PROBE_LOSS_PCT, value=round(state.loss_pct, 3)))
        if state.loss_pct < 100.0:
            samples.append(Sample(metric=Metric.PROBE_RTT_MS, value=round(state.rtt_ms, 3)))
            samples.append(Sample(metric=Metric.PROBE_JITTER_MS, value=round(state.jitter_ms, 3)))
    return samples


class AgentMeasurement:
    """What the live agent would measure from the model at successive instants.

    * Error and discard rates come from whole-number counters: the count of events since
      the previous instant divided by the interval (omitted on the first instant, as the
      agent's first poll has no previous counter).
    * CPU is the mean of the two per-core loads, each a whole percentage (``model +- 1``).
    * Memory is a whole number of KB of ``mem_total_kb``.
    * Each probe run sends ``PROBE_COUNT`` echoes, lost with the model's loss probability
      and answered after ``max(0, rtt + N(0, jitter))`` ms, the simulator's echo delay.
    """

    def __init__(self, spec: DeviceSpec, seed: int) -> None:
        self._spec = spec
        self._rng = random.Random(f"{seed}:{spec.name}:measurement")  # noqa: S311 - simulation
        self._counts: dict[tuple[str | None, str], float] = {}
        self._last_t: float | None = None

    def samples(self, t: float, state: DeviceState) -> list[Sample]:
        dt = None if self._last_t is None else t - self._last_t
        self._last_t = t
        out: list[Sample] = []
        for sample in state_to_samples(self._spec, state, probes=False):
            measured = self._measure(sample, dt)
            if measured is not None:
                out.append(measured)
        out.extend(self._probe(state).samples())
        return out

    def _measure(self, sample: Sample, dt: float | None) -> Sample | None:
        metric = sample.metric
        if metric in _COUNTER_METRICS:
            key = (sample.interface, metric)
            before = self._counts.get(key, 0.0)
            after = before + sample.value * (dt or 0.0)
            self._counts[key] = after
            if dt is None or dt <= 0:
                return None
            rate = (math.floor(after) - math.floor(before)) / dt
            return Sample(metric=metric, value=rate, interface=sample.interface)
        if metric == Metric.CPU_PCT:
            loads = [round(min(100.0, max(0.0, sample.value + d))) for d in (-1.0, 1.0)]
            return Sample(metric=metric, value=sum(loads) / 2.0)
        if metric == Metric.MEM_USED_PCT:
            total = self._spec.mem_total_kb
            used = round(total * sample.value / 100.0)
            return Sample(metric=metric, value=100.0 * used / total)
        return sample

    def _probe(self, state: DeviceState) -> ProbeResult:
        loss = state.loss_pct / 100.0
        rtts = tuple(
            max(0.0, self._rng.gauss(state.rtt_ms, state.jitter_ms))
            for _ in range(PROBE_COUNT)
            if self._rng.random() >= loss
        )
        return ProbeResult(sent=PROBE_COUNT, rtts_ms=rtts)
