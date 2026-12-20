"""Canonical metric names shared by the agent, the simulator and the backend.

Interface metrics carry the interface name in ``Sample.interface``; device metrics
leave it empty.
"""

from __future__ import annotations

from enum import StrEnum


class Metric(StrEnum):
    # Interface metrics (from IF-MIB, rates computed by the agent)
    IF_IN_BPS = "if_in_bps"
    IF_OUT_BPS = "if_out_bps"
    IF_IN_UTIL_PCT = "if_in_util_pct"
    IF_OUT_UTIL_PCT = "if_out_util_pct"
    IF_IN_ERRORS_PS = "if_in_errors_ps"
    IF_OUT_ERRORS_PS = "if_out_errors_ps"
    IF_IN_DISCARDS_PS = "if_in_discards_ps"
    IF_OUT_DISCARDS_PS = "if_out_discards_ps"
    IF_OPER_UP = "if_oper_up"

    # Device metrics (SNMPv2-MIB, HOST-RESOURCES-MIB)
    SNMP_UP = "snmp_up"
    UPTIME_S = "uptime_s"
    CPU_PCT = "cpu_pct"
    MEM_USED_PCT = "mem_used_pct"

    # Reachability probes (ICMP, TCP connect, UDP echo)
    PROBE_RTT_MS = "probe_rtt_ms"
    PROBE_JITTER_MS = "probe_jitter_ms"
    PROBE_LOSS_PCT = "probe_loss_pct"


INTERFACE_METRICS: frozenset[Metric] = frozenset(
    {
        Metric.IF_IN_BPS,
        Metric.IF_OUT_BPS,
        Metric.IF_IN_UTIL_PCT,
        Metric.IF_OUT_UTIL_PCT,
        Metric.IF_IN_ERRORS_PS,
        Metric.IF_OUT_ERRORS_PS,
        Metric.IF_IN_DISCARDS_PS,
        Metric.IF_OUT_DISCARDS_PS,
        Metric.IF_OPER_UP,
    }
)

UNITS: dict[Metric, str] = {
    Metric.IF_IN_BPS: "bit/s",
    Metric.IF_OUT_BPS: "bit/s",
    Metric.IF_IN_UTIL_PCT: "%",
    Metric.IF_OUT_UTIL_PCT: "%",
    Metric.IF_IN_ERRORS_PS: "1/s",
    Metric.IF_OUT_ERRORS_PS: "1/s",
    Metric.IF_IN_DISCARDS_PS: "1/s",
    Metric.IF_OUT_DISCARDS_PS: "1/s",
    Metric.IF_OPER_UP: "bool",
    Metric.SNMP_UP: "bool",
    Metric.UPTIME_S: "s",
    Metric.CPU_PCT: "%",
    Metric.MEM_USED_PCT: "%",
    Metric.PROBE_RTT_MS: "ms",
    Metric.PROBE_JITTER_MS: "ms",
    Metric.PROBE_LOSS_PCT: "%",
}
