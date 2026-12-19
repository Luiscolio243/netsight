# ADR-0001: Redis Streams behind a `MessageBus` interface

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

Collectors produce a continuous flow of metric batches and syslog events that several
independent consumers need: the storage writer, the online detector and the live
dashboard. We need buffering, consumer groups and replay of unacknowledged messages, on
a footprint small enough for a laptop, a Raspberry Pi edge and a single t4g instance.
Kafka gives the strongest guarantees but is heavy to run for this scale; MQTT fits the
edge but has no consumer groups or retention by itself.

## Decision

- Producers and consumers depend only on a small `MessageBus` protocol
  (`publish`, `consume` with consumer groups, `ack`, `tail` for broadcast) defined in
  `netsight_common.bus`.
- The first implementation uses **Redis Streams**: `XADD ... MAXLEN ~` for bounded
  memory, `XREADGROUP` + `XACK`, `XAUTOCLAIM` to recover messages from crashed
  consumers, and a dead-letter stream after N delivery attempts.
- An in-memory implementation backs the unit tests.
- Delivery is **at-least-once**; every consumer is idempotent.
- Messages are versioned Pydantic v2 models (`metrics.v1`, `syslog.v1`, `anomalies.v1`)
  encoded as JSON; one message carries one batch of samples.

## Consequences

- Kafka or MQTT can be added as another implementation without touching callers.
- Redis is a single point of failure in the MVP; HA is out of scope and documented.
- Stream length is capped, so a long consumer outage loses the oldest data; consumer lag
  is exported to Prometheus to make this visible.
- JSON costs CPU; if the load test shows it is the bottleneck we switch the codec, not
  the interface.
