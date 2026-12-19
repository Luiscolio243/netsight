# ADR-0003: Event-level precision, recall and F1 with an explicit tolerance window

- **Status:** Accepted (exact parameters fixed in Phase 3, in `docs/evaluation.md`)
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

## Consequences

- Results are comparable across models and honest about false alarms.
- The tolerance value changes the numbers, so it is always printed next to them.
- Evaluation code is unit-tested on hand-made cases (exact boundaries, overlapping
  faults, alarm bursts).
