# ADR-0004: Narrow `samples` hypertable with a `series` dictionary

- **Status:** Accepted (retention and chunk values to be validated in Phase 1)
- **Date:** 2026-12-18

## Context

Devices expose different metric sets (interfaces vary per device, probes are optional),
and the detector works per series. A wide table (one column per metric) needs schema
changes for every new metric and stores many NULLs; a fully generic table with text
labels on every row wastes space and index size.

## Decision

- `series(id, device_id, interface_id NULL, metric, unit)` with a unique key on
  `(device_id, interface_id, metric)`.
- Hypertable `samples(ts timestamptz, series_id int, value double precision)`, primary
  key `(series_id, ts)` so re-delivered messages are ignored (idempotent writes).
- Chunk interval 1 day; compression after 3 days (`segmentby series_id`,
  `orderby ts DESC`); raw retention 30 days.
- Continuous aggregates `samples_5m` and `samples_1h` (avg, min, max, count), retention
  180 days and 2 years; the API chooses the resolution from the requested range.
- The writer caches `series` ids and creates missing series on first sight.

## Consequences

- New metrics need no migration; rows stay small and compress well.
- Reads that need several metrics of one device join through `series`; acceptable at
  this scale and covered by indexes.
