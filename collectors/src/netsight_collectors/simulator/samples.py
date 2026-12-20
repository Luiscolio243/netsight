"""Direct mode: the samples an agent would publish, computed straight from the model.

Used for the history backfill and for load tests, where the bottleneck under test is
the pipeline, not the SNMP responder.
"""

from __future__ import annotations

from netsight_common.metrics import Metric
from netsight_common.schemas import Sample
from netsight_common.synth import DeviceSpec, DeviceState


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
