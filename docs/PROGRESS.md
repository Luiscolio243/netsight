# NetSight — Progress log

> Read this file and `CLAUDE.md` at the start of every session. Update it when a phase
> closes or a session ends: what was done, decisions, what is pending, measured numbers.

## Current status

- **Phase:** 1 — Ingestion — **closed** (2026-12-20), merged into `main`.
- **Next:** Phase 2 — API & dashboard. Present a short plan and wait for the owner's
  go-ahead before writing code.

## Phase checklist

MVP

- [x] Phase 0 — Environment & plan
- [x] Phase 1 — Ingestion (collectors, simulator, bus, writer, syslog)
- [ ] Phase 2 — API & dashboard
- [ ] Phase 3 — Anomaly detection (baselines, Isolation Forest, event-level eval, NAB)
- [ ] Phase 4 — Alerts (rules, dedup, cooldown, Telegram, email)
- [ ] Phase 6 — Documentation (README, ADRs, demo script)

Extensions (only after the MVP is closed **and** confirmed)

- [ ] Phase 3b — LSTM autoencoder
- [ ] Phase 5 — AWS (Terraform, CI/CD to ECR, load test, Parquet archival, costs)

## Environment — 2026-12-18

Host: Windows 11, Intel i5-1240P (16 logical cores, x86_64), 15.7 GB RAM, ~250 GB free.

| Tool | Required | Version | Status |
|---|---|---|---|
| Docker Desktop | yes | engine 29.2.1, Compose v5.0.2, buildx v0.31.1 | OK; buildx supports linux/arm64. Start Docker Desktop from a normal terminal, not from the agent's sandboxed shell. |
| Python 3.12 | yes | 3.12.16 (managed by uv) | Installed by `uv python install 3.12`; system Pythons 3.13–3.15 untouched |
| uv | yes | 0.14.0 | Installed (winget `astral-sh.uv`) |
| GNU make | yes | 4.4.1 | Installed (winget `ezwinports.make`) |
| Node LTS | yes | 26.15.1 "Lithium" | Installed (winget `OpenJS.NodeJS.LTS`) |
| pre-commit | yes | — | Will be a dev dependency in the uv workspace |
| git / GitHub CLI | yes | 2.55 / 2.101 (authenticated) | OK. Repo initialised on `main`; no remote yet |
| Terraform, AWS CLI | Phase 5 | — | Not installed (not needed until Phase 5) |
| Locust / k6 | Phase 5 | — | Not installed (Locust via uv when needed) |

## Decisions

All accepted on 2026-12-18 and recorded in [`docs/adr/`](adr/README.md):

- ADR-0001 Redis Streams behind `MessageBus` · ADR-0002 Timescale on EC2/EBS, not RDS ·
  ADR-0003 event-level F1 with tolerance window · ADR-0004 narrow `samples` hypertable ·
  ADR-0005 single edge agent, rates at the edge · ADR-0006 simulator with real protocols +
  direct mode · ADR-0007 uv workspace + `libs/common` · ADR-0008 detection independent
  from storage · ADR-0009 SMTP everywhere (Mailpit / SES) · ADR-0010 ECharts ·
  ADR-0011 Parquet archival deferred to Phase 5.
- Repo root is this folder (`Monitoreo/`); the GitHub repository will be named `netsight`.

Still open (owner):

- GitHub repository visibility and license (MIT proposed) — needed before CI runs.
- Telegram bot token and alert recipients — needed in Phase 4.

## Measured numbers

| Metric | Target | Value | Where measured |
|---|---|---|---|
| Event-level F1, synthetic test set (Isolation Forest) | ≥ 0.85 | — | Phase 3 |
| Event-level F1, NAB | report honestly | — | Phase 3 |
| Detection delay (median / p95) | report | — | Phase 3 |
| Inference latency p95 | report | — | Phase 3 |
| Alert latency p95 | < 5 s | — | Phase 4 |
| Max sustained ingestion (local, 1 writer) | ≥ 50,000 metrics/min | **~1.5 M samples/min**, p95 ingest latency 0.74 s ([details](benchmarks/README.md)) | Phase 1 local benchmark (2026-12-20); Phase 5 repeats on AWS |
| Ingest latency at the simulated fleet's rate (bus entry → commit) | report | p50 7.6 ms · p95 15 ms · p99 20 ms (10 devices, ~1,780 samples/min) | Phase 1 |
| Injected link-down → visible in TimescaleDB | report | 12–14 s (bounded by the 15 s SNMP interval) | Phase 1 integration test |
| Test coverage | ≥ 70% `backend/` | backend 95%, overall 91% (140 tests) | Phase 1 |

## Session log

### 2026-12-18 — Phase 0

- Checked the development environment; installed uv, Python 3.12 (via uv), GNU make and
  Node 26 LTS after approval.
- Wrote `CLAUDE.md`, `docs/architecture.md` (accepted), ADR-0001 … ADR-0011, this file.
- `git init` on `main`; added `.gitignore`, `.gitattributes` (LF), `.editorconfig`.
- Pending: Docker engine check (buildx arm64), owner go-ahead for the Phase 1 plan.

### 2026-12-19 / 20 — Phase 1 (ingestion)

Done (branch `feat/phase-1-ingestion`, merged into `main`):

- `libs/common`: message schemas (pydantic v2, frozen), `MessageBus` protocol with Redis
  Streams and in-memory implementations, a generic `StreamConsumer` (ack after success,
  reclaim of stale messages, dead-letter topic, waits for the broker at start-up),
  JSON logging, shared synthetic traffic and fault models.
- Edge agent (`netsight-agent`): YAML config (devices, SNMP v2c/v3, probes, intervals;
  secrets only from environment variables), asyncio SNMP polling with GETBULK and
  counter→rate conversion at the edge (wrap/reboot aware), ICMP/TCP/UDP-echo probes,
  UDP syslog listener (RFC 5424, RFC 3164, Cisco IOS), buffered publisher that drops the
  oldest data when the bus is down.
- Simulator (`netsight-simulator`): one real SNMP agent per virtual device (v2c +
  v3 authPriv), UDP echo with simulated RTT/loss, syslog on link changes and CPU hogs,
  deterministic day-based fault schedule + HTTP control API, JSONL ground-truth log,
  one-shot 2-day backfill, direct mode for load tests, `agent-config` generator.
- Backend: Alembic migration (hypertables, compression, retention, real-time 5 m / 1 h
  continuous aggregates), `netsight-migrate`, `netsight-writer` (idempotent set-based
  inserts, id caches with expiry, latency histograms).
- `docker compose up` from the repo root: TimescaleDB, Redis, migrate, writer,
  simulator, backfill, agent, Prometheus, Grafana (pipeline + devices dashboards).
- Tests: unit, real-protocol end-to-end (agent ↔ simulator over SNMP/UDP), database
  tests against TimescaleDB (`NETSIGHT_TEST_DATABASE_URL`), compose integration tests
  (`make test-integration`), ingestion benchmark (`make bench-ingest`).
- CI workflow (`.github/workflows/ci.yml`): lint/format/types, tests with Redis and
  Timescale services + backend coverage gate, compose integration test, multi-arch image
  builds (amd64 + arm64, no push). **Not run yet: the repository has no GitHub remote.**

Decisions taken during the phase:

- UDP echo instead of TCP echo for simulated probes (ADR-0006 amended).
- Writes use `INSERT ... SELECT unnest(...) ON CONFLICT DO NOTHING` instead of `COPY`, to
  stay idempotent under redelivery (architecture §5).
- Host ports default to 5434 (Timescale), 6380 (Redis), 8091 (simulator API), 9090,
  3000, 9103 — all bound to 127.0.0.1 and configurable in `.env` (5432 and 8090 were
  taken on this machine; 15432 fell in a Windows-reserved range).
- The SNMP library needs `cryptography` for SNMPv3 privacy (AES); added as a dependency.

Pending / known limitations:

- CI has never run (needs the GitHub remote; visibility and license still open).
- Grafana reads TimescaleDB with the main database user; a read-only role comes with
  Phase 2 together with the API users.
- After changing `SIM_SEED` or `SIM_DEVICES`, run `make agent-config` (CI checks the
  committed file matches the defaults).
- Ingest latency grows with load (one writer, batches of 500 messages); add writer
  consumers if later phases need it.

