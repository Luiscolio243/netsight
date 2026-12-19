# ADR-0002: TimescaleDB self-managed on EC2 + EBS gp3, not Amazon RDS

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

NetSight stores metrics as time series and relies on TimescaleDB features: hypertables,
native compression, retention policies and continuous aggregates. Amazon RDS for
PostgreSQL does not support the TimescaleDB extension, so using RDS would mean giving up
those features or reimplementing them by hand (partitioning, rollup jobs). Timescale's
managed cloud service is outside the 30 USD/month budget for a portfolio project.

## Decision

- Locally: the official `timescale/timescaledb` container in Docker Compose.
- In AWS (Phase 5): the same container on an EC2 Graviton (t4g) instance with an
  **EBS gp3** data volume. **No RDS.**
- Schema, hypertables, policies and aggregates are created by Alembic migrations, so the
  database is reproducible from code in any environment.

## Consequences

- Same database behaviour in local and cloud environments.
- We own backups, upgrades and monitoring: EBS snapshots (scheduled with Data Lifecycle
  Manager) and Prometheus metrics for the database are part of Phase 5.
- No automatic failover; acceptable for a single-AZ demo environment and documented as a
  known limitation.
