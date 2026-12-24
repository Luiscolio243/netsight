# ADR-0003: Event-level precision, recall and F1 with an explicit tolerance window

- **Status:** Accepted; parameters fixed in Phase 3 (see *Parameters* below and
  `docs/evaluation.md`)
- **Date:** 2026-12-18

## Context

Network faults are intervals (a link is down for 4 minutes), while detectors emit
alarms on individual samples. Point-wise metrics reward long faults, punish a detector
that fires once at the right moment, and can be inflated by "point adjustment"
tricks. Operators care about two things: was the incident caught, and how many false
incidents were raised.

## Decision

- A labelled fault is an interval `[start, end]`.
- A fault is **detected** if at least one alarm falls within
  `[start, end + tolerance]`. The tolerance is an explicit, documented parameter.
- Alarms outside every tolerance window are merged into **false-positive events**
  (consecutive alarms closer than a gap threshold count as one event).
- Precision = detected-alarm events / all alarm events; recall = detected faults /
  all faults; F1 is their harmonic mean.
- **Detection delay** = first alarm inside the window − fault start, reported as median
  and p95, separately from F1.
- The same definition is applied to the synthetic test set and to NAB (using NAB's
  labelled anomaly windows); NAB's own score may be reported in addition.

## Parameters (Phase 3)

- Tolerance: **300 s** after the fault ends. A detection counts for a fault only if it is
  on a series the fault affects (same device, same interface for interface faults, a
  metric the fault disturbs); elsewhere it is a false alarm.
- False-positive events: per device, a group starts at a false alarm and absorbs the
  false alarms that open less than **300 s** after it. Groups do not chain, so a
  detector that alarms all day long cannot collapse into one event.
- An alarm is an *anomaly opening* (two of the last three samples flagged), not a single
  flagged sample; see `docs/evaluation.md`.
- NAB: the window itself is the tolerance (no extra slack); false alarms are grouped
  per series, 20 sampling intervals apart. NAB's own score is not reported.

## Consequences

- Results are comparable across models and honest about false alarms.
- The tolerance value changes the numbers, so it is always printed next to them.
- Evaluation code is unit-tested on hand-made cases (exact boundaries, overlapping
  faults, alarm bursts).
