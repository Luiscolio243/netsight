# Architecture Decision Records

Short records of the decisions that shape NetSight. Each one states the context, the
decision and its consequences. A superseded ADR is kept and marked as such.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-redis-streams-behind-messagebus.md) | Redis Streams behind a `MessageBus` interface | Accepted |
| [0002](0002-timescaledb-self-managed-not-rds.md) | TimescaleDB self-managed on EC2 + EBS gp3, not RDS | Accepted |
| [0003](0003-event-level-evaluation-metric.md) | Event-level precision/recall/F1 with a tolerance window | Accepted |
| [0004](0004-narrow-samples-hypertable.md) | Narrow `samples` hypertable with a `series` dictionary | Accepted |
| [0005](0005-single-edge-agent.md) | One edge agent with pluggable collectors; rates at the edge | Accepted |
| [0006](0006-simulator-real-protocols.md) | Simulator speaks real protocols, plus a direct mode | Accepted |
| [0007](0007-uv-workspace-monorepo.md) | uv workspace monorepo with `libs/common` | Accepted |
| [0008](0008-detection-independent-from-storage.md) | Detection path independent from the storage path | Accepted |
| [0009](0009-email-via-smtp-everywhere.md) | Email through SMTP everywhere (Mailpit / SES SMTP) | Accepted |
| [0010](0010-echarts-for-time-series.md) | ECharts for time-series charts | Accepted |
| [0011](0011-defer-parquet-archival.md) | S3/Parquet archival deferred to Phase 5 | Accepted |
| [0012](0012-jwt-access-and-refresh-tokens.md) | JWT access token in memory, refresh token in an HttpOnly cookie | Accepted |
| [0013](0013-online-detector.md) | Online detector: bundle trained at image build, per-series state, daily baselines | Accepted |
