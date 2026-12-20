"""Fault definitions and the metrics each fault is expected to disturb (ground truth)."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from netsight_common.metrics import Metric


class FaultKind(StrEnum):
    LINK_DOWN = "link_down"
    FLAPPING = "flapping"
    SATURATION = "saturation"
    PACKET_LOSS = "packet_loss"
    DEGRADATION = "degradation"


INTERFACE_FAULTS: frozenset[FaultKind] = frozenset(
    {FaultKind.LINK_DOWN, FaultKind.FLAPPING, FaultKind.SATURATION}
)

AFFECTED_METRICS: dict[FaultKind, frozenset[Metric]] = {
    FaultKind.LINK_DOWN: frozenset(
        {
            Metric.IF_OPER_UP,
            Metric.IF_IN_BPS,
            Metric.IF_OUT_BPS,
            Metric.IF_IN_UTIL_PCT,
            Metric.IF_OUT_UTIL_PCT,
        }
    ),
    FaultKind.FLAPPING: frozenset(
        {
            Metric.IF_OPER_UP,
            Metric.IF_IN_BPS,
            Metric.IF_OUT_BPS,
            Metric.IF_IN_UTIL_PCT,
            Metric.IF_OUT_UTIL_PCT,
            Metric.IF_IN_ERRORS_PS,
        }
    ),
    FaultKind.SATURATION: frozenset(
        {
            Metric.IF_OUT_BPS,
            Metric.IF_OUT_UTIL_PCT,
            Metric.IF_OUT_DISCARDS_PS,
            Metric.PROBE_RTT_MS,
            Metric.PROBE_JITTER_MS,
            Metric.PROBE_LOSS_PCT,
        }
    ),
    FaultKind.PACKET_LOSS: frozenset(
        {Metric.PROBE_LOSS_PCT, Metric.PROBE_RTT_MS, Metric.PROBE_JITTER_MS}
    ),
    FaultKind.DEGRADATION: frozenset(
        {Metric.CPU_PCT, Metric.MEM_USED_PCT, Metric.PROBE_RTT_MS, Metric.IF_IN_ERRORS_PS}
    ),
}


class Fault(BaseModel):
    """A fault on one device (and one interface for link-level faults)."""

    model_config = ConfigDict(frozen=True)

    id: str
    kind: FaultKind
    device: str
    interface: str | None = None
    start: float
    """Epoch seconds (inclusive)."""
    end: float
    """Epoch seconds (exclusive)."""
    magnitude: float = Field(default=1.0, ge=0.0, le=1.0)
    source: Literal["schedule", "manual", "backfill", "dataset"] = "schedule"

    @property
    def duration(self) -> float:
        return self.end - self.start

    def active(self, t: float) -> bool:
        return self.start <= t < self.end

    def progress(self, t: float) -> float:
        """Fraction of the fault elapsed at ``t``, clamped to ``[0, 1]``."""
        if self.end <= self.start:
            return 1.0
        return min(1.0, max(0.0, (t - self.start) / (self.end - self.start)))

    def affects(self, metric: str, interface: str | None) -> bool:
        """Whether the series ``(device, interface, metric)`` is expected to show this fault."""
        if metric not in AFFECTED_METRICS[self.kind]:
            return False
        if self.kind in INTERFACE_FAULTS and metric.startswith("if_"):
            return interface == self.interface
        return True
