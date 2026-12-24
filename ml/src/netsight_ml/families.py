"""Which series are scored, and how they are grouped into model families."""

from __future__ import annotations

from enum import StrEnum

from netsight_common.metrics import Metric


class Family(StrEnum):
    TRAFFIC = "traffic"
    LINK = "link"
    ERRORS = "errors"
    CPU_MEM = "cpu_mem"
    LATENCY = "latency"
    LOSS = "loss"
    GENERIC = "generic"
    """Pooled continuous families; used only to score external data (NAB)."""


FAMILY_OF: dict[str, Family] = {
    Metric.IF_IN_BPS: Family.TRAFFIC,
    Metric.IF_OUT_BPS: Family.TRAFFIC,
    Metric.IF_OPER_UP: Family.LINK,
    Metric.IF_IN_ERRORS_PS: Family.ERRORS,
    Metric.IF_OUT_DISCARDS_PS: Family.ERRORS,
    Metric.CPU_PCT: Family.CPU_MEM,
    Metric.MEM_USED_PCT: Family.CPU_MEM,
    Metric.PROBE_RTT_MS: Family.LATENCY,
    Metric.PROBE_JITTER_MS: Family.LATENCY,
    Metric.PROBE_LOSS_PCT: Family.LOSS,
}
"""Scored metrics. The others (utilisation, outbound errors, inbound discards, uptime,
SNMP reachability) duplicate one of these or carry no fault signal in the simulator."""

SCORED_METRICS: frozenset[str] = frozenset(FAMILY_OF)

DEVICE_FAMILIES: tuple[Family, ...] = (
    Family.TRAFFIC,
    Family.LINK,
    Family.ERRORS,
    Family.CPU_MEM,
    Family.LATENCY,
    Family.LOSS,
)

POOLED_INTO_GENERIC: frozenset[Family] = frozenset({Family.TRAFFIC, Family.CPU_MEM, Family.LATENCY})

_SCALE_FLOOR: dict[str, float] = {
    Metric.IF_IN_BPS: 1e5,
    Metric.IF_OUT_BPS: 1e5,
    Metric.IF_OPER_UP: 0.05,
    Metric.IF_IN_ERRORS_PS: 0.1,
    Metric.IF_OUT_DISCARDS_PS: 0.1,
    Metric.CPU_PCT: 0.5,
    Metric.MEM_USED_PCT: 0.5,
    Metric.PROBE_RTT_MS: 0.1,
    Metric.PROBE_JITTER_MS: 0.1,
    Metric.PROBE_LOSS_PCT: 2.0,
}
RELATIVE_FLOOR = 0.01
"""The scale is never below 1 % of the series level."""


def scale_floor(metric: str) -> float:
    """Smallest noise scale for a metric: series that are flat most of the time (link
    status, errors, loss) have a median absolute deviation of zero."""
    return _SCALE_FLOOR.get(metric, 1e-9)
