"""Event-level precision, recall, F1 and detection delay (ADR-0003, docs/evaluation.md).

Definitions, exactly as implemented:

* A **detection** is an anomaly opened by a detector on one series at ``opened_at``.
* A labelled **event** (a fault, or a NAB window) is the interval ``[start, end)``. It is
  **detected** when some detection opens inside ``[start, end + tolerance]`` on a series
  the event affects (same device, the same interface for link faults, and a metric the
  fault disturbs). Its **delay** is the first such ``opened_at`` minus ``start``.
* Only events that start inside the scored period count. Detections inside the window of
  an event that does not count (it started during the warm-up) are ignored.
* Every other detection is a false alarm. On each device, false alarms are grouped in
  time order: a **false-positive event** starts at a false alarm and takes in every later
  false alarm that opens less than ``gap`` after *that first one*. Groups do not chain,
  so a detector that keeps re-alarming all day earns one false-positive event per
  ``gap``, not one per day.
* precision = detected events / (detected events + false-positive events);
  recall = detected events / events; F1 = their harmonic mean (0 when both are 0).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

import numpy as np


@dataclass(frozen=True, slots=True)
class Detection:
    device: str
    interface: str | None
    metric: str
    opened_at: float
    closed_at: float | None = None
    peak: float = 0.0


@dataclass(frozen=True, slots=True)
class Event:
    id: str
    device: str
    kind: str
    start: float
    end: float
    affects: Callable[[str, str | None], bool] = field(compare=False)
    """``affects(metric, interface)``: whether a series shows this event."""


@dataclass(frozen=True, slots=True)
class EventScore:
    events: int
    detected: int
    false_positive_events: int
    precision: float
    recall: float
    f1: float
    delays_s: tuple[float, ...]
    recall_by_kind: dict[str, tuple[int, int]]
    """kind -> (detected, events)."""
    detected_ids: frozenset[str]
    late_by_kind: dict[str, int] = field(default_factory=dict)
    """kind -> events first detected only after they had ended (in the tolerance tail)."""

    @property
    def delay_median_s(self) -> float | None:
        return float(np.median(self.delays_s)) if self.delays_s else None

    @property
    def delay_p95_s(self) -> float | None:
        return float(np.percentile(self.delays_s, 95)) if self.delays_s else None

    def f1_without(self, kind: str) -> float:
        """F1 when events of ``kind`` are left out (their detections are not false alarms)."""
        hit, total = self.recall_by_kind.get(kind, (0, 0))
        return _f1(self.detected - hit, self.events - total, self.false_positive_events)


def _f1(detected: int, events: int, false_positives: int) -> float:
    precision = detected / (detected + false_positives) if detected + false_positives else 0.0
    recall = detected / events if events else 0.0
    return 2 * precision * recall / (precision + recall) if precision + recall else 0.0


def score_events(
    detections: Iterable[Detection],
    events: Sequence[Event],
    *,
    scored_start: float,
    scored_end: float,
    tolerance_s: float,
    gap_s: float,
) -> EventScore:
    counted = [e for e in events if scored_start <= e.start < scored_end]
    counted_ids = {e.id for e in counted}
    by_device: dict[str, list[Event]] = defaultdict(list)
    for event in events:
        by_device[event.device].append(event)

    first: dict[str, float] = {}
    false_alarms: dict[str, list[float]] = defaultdict(list)
    for d in detections:
        matched = [
            e
            for e in by_device.get(d.device, ())
            if e.start <= d.opened_at <= e.end + tolerance_s and e.affects(d.metric, d.interface)
        ]
        hits = [e for e in matched if e.id in counted_ids]
        for e in hits:
            first[e.id] = min(first.get(e.id, d.opened_at), d.opened_at)
        if matched or not scored_start <= d.opened_at < scored_end + tolerance_s:
            continue
        false_alarms[d.device].append(d.opened_at)

    fp_events = 0
    for times in false_alarms.values():
        times.sort()
        group_start = -np.inf
        for t in times:
            if t - group_start >= gap_s:
                fp_events += 1
                group_start = t

    by_kind: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    late: dict[str, int] = defaultdict(int)
    delays: list[float] = []
    for e in counted:
        by_kind[e.kind][1] += 1
        if e.id in first:
            by_kind[e.kind][0] += 1
            delays.append(first[e.id] - e.start)
            late[e.kind] += first[e.id] >= e.end
    detected = len(first)
    precision = detected / (detected + fp_events) if detected + fp_events else 0.0
    recall = detected / len(counted) if counted else 0.0
    return EventScore(
        events=len(counted),
        detected=detected,
        false_positive_events=fp_events,
        precision=precision,
        recall=recall,
        f1=_f1(detected, len(counted), fp_events),
        delays_s=tuple(sorted(delays)),
        recall_by_kind={k: (v[0], v[1]) for k, v in sorted(by_kind.items())},
        detected_ids=frozenset(first),
        late_by_kind={k: late[k] for k in sorted(by_kind)},
    )
