# ADR-0008: The detection path does not depend on the storage path

- **Status:** Accepted; refined by [ADR-0013](0013-online-detector.md) (daily baseline
  refit reads the database off the scoring path)
- **Date:** 2026-12-18

## Context

The alert-latency target is p95 < 5 s from the moment a sample enters the pipeline to
the moment the notification is sent. Database writes are batched for throughput and can
slow down under load, during compression jobs or while the database restarts.

## Decision

- The storage writer and the online detector are **separate consumer groups** on the same
  `metrics.v1` stream. The detector never waits for, or reads back, the database to score
  new samples.
- The detector keeps a per-series ring buffer in memory and warms it up from the database
  (or the simulator backfill) only at startup.
- Pipeline entry time is the Redis stream entry id (server clock), so agent clock skew
  does not affect the latency measurement.

## Consequences

- Alert latency is bounded by bus → detector → alerter → notifier, not by write
  batching.
- Detector state is lost on restart and rebuilt from history; until warm-up completes
  the affected series are not scored, and this is logged and counted.
