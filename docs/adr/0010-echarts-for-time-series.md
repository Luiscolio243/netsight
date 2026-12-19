# ADR-0010: ECharts for the dashboard's time-series charts

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

The device detail view shows several metrics over ranges from minutes to months, with
anomaly intervals highlighted and live points appended over WebSocket. The stack allows
Recharts or ECharts.

## Decision

Use **Apache ECharts** through a thin typed React wrapper.

## Consequences

- Canvas rendering, data sampling and built-in zoom (`dataZoom`) handle tens of thousands
  of points per chart; `markArea` draws anomaly intervals.
- Larger bundle than Recharts; mitigated by importing only the needed ECharts modules.
- Less idiomatic React than Recharts; the wrapper isolates the imperative API and is
  covered by Vitest.
