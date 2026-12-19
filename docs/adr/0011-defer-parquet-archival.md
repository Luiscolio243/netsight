# ADR-0011: S3/Parquet archival is deferred to Phase 5

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

The stack lists S3 with Parquet for historical data, but none of the MVP phases (1–4)
requires it, and the project prioritises finished, measured features over breadth.
TimescaleDB retention and continuous aggregates already cover the MVP's history needs.

## Decision

- No archival job in the MVP.
- In Phase 5, add an archiver that exports compressed chunks older than the raw
  retention to Parquet on S3 (an S3-compatible endpoint can be used locally if needed).

## Consequences

- One less service in the MVP compose stack.
- Raw samples older than 30 days are only available as 5-minute and 1-hour aggregates
  until Phase 5.
