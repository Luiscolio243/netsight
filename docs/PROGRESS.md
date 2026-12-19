# NetSight — Progress log

> Read this file and `CLAUDE.md` at the start of every session. Update it when a phase
> closes or a session ends: what was done, decisions, what is pending, measured numbers.

## Current status

- **Phase:** 0 — Environment & plan — **closed** (2026-12-18)
- **Next:** Phase 1 — Ingestion (collectors + pipeline). Short plan presented, waiting for
  the owner's go-ahead before writing code.

## Phase checklist

MVP

- [x] Phase 0 — Environment & plan
- [ ] Phase 1 — Ingestion (collectors, simulator, bus, writer, syslog)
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
| Docker Desktop | yes | client 29.2.1, Compose v5.0.2, buildx v0.31.1 | Installed, but the engine did not respond after Docker Desktop was started (may need attention in its window). **arm64 builder check pending.** |
| Python 3.12 | yes | 3.12.16 (managed by uv) | Installed by `uv python install 3.12`; system Pythons 3.13–3.15 untouched |
| uv | yes | 0.14.0 | Installed (winget `astral-sh.uv`) |
| GNU make | yes | 4.4.1 | Installed (winget `ezwinports.make`) |
| Node LTS | yes | 26.15.1 "Lithium" (replacing 22.22.0) | Installing (winget `OpenJS.NodeJS.LTS`, needs UAC approval) |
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

None yet.

| Metric | Target | Value | Where measured |
|---|---|---|---|
| Event-level F1, synthetic test set (Isolation Forest) | ≥ 0.85 | — | Phase 3 |
| Event-level F1, NAB | report honestly | — | Phase 3 |
| Detection delay (median / p95) | report | — | Phase 3 |
| Inference latency p95 | report | — | Phase 3 |
| Alert latency p95 | < 5 s | — | Phase 4 |
| Max sustained ingestion | ≥ 50,000 metrics/min | — | Phase 1 (local benchmark), Phase 5 (load test) |

## Session log

### 2026-12-18 — Phase 0

- Checked the development environment; installed uv, Python 3.12 (via uv), GNU make and
  Node 26 LTS after approval.
- Wrote `CLAUDE.md`, `docs/architecture.md` (accepted), ADR-0001 … ADR-0011, this file.
- `git init` on `main`; added `.gitignore`, `.gitattributes` (LF), `.editorconfig`.
- Pending: Docker engine check (buildx arm64), owner go-ahead for the Phase 1 plan.
