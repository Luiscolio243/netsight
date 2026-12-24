# NetSight — Progress log

> Read this file and `CLAUDE.md` at the start of every session. Update it when a phase
> closes or a session ends: what was done, decisions, what is pending, measured numbers.

## Current status

- **Phase:** 3 — Anomaly detection — **closed** (2026-12-23), branch
  `feat/phase-3-detection`, merged into `main`.
- **Next:** Phase 4 — Alerts. Present a short plan and wait for the owner's go-ahead
  before writing code. The online detector runs the rolling z-score by default (owner
  decision, 2026-12-23).

## Phase checklist

MVP

- [x] Phase 0 — Environment & plan
- [x] Phase 1 — Ingestion (collectors, simulator, bus, writer, syslog)
- [x] Phase 2 — API & dashboard (REST + WebSocket API, JWT auth, React dashboard)
- [x] Phase 3 — Anomaly detection (baselines, Isolation Forest, event-level eval, NAB)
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
  ADR-0011 Parquet archival deferred to Phase 5 · ADR-0012 JWT access token in memory,
  refresh token in an HttpOnly cookie (2026-12-20) · ADR-0013 online detector: bundle
  trained at image build, per-series state, daily baselines (2026-12-23; refines
  ADR-0008; ADR-0003 got its exact parameters).
- Repo root is this folder (`Monitoreo/`). GitHub repository (owner, 2026-12-23):
  <https://github.com/Luiscolio243/netsight>, **public**, MIT licence. Commits use the
  GitHub noreply address (local `git config user.email`); the history was rewritten to
  it before the first push, so commit hashes from before 2026-12-23 changed.
- **Language (owner, 2026-12-20):** everything an operator reads is in Spanish (`es-MX`):
  the dashboard, the summaries the system writes for anomalies and, in Phase 4, alert
  messages. Code, identifiers, logs, commits, README and ADRs stay in English
  (CLAUDE.md). API codes (`link_down`, `cpu_pct`, …) are translated in one place,
  `frontend/src/lib/labels.ts`; device syslog text is shown as the device sends it.

Still open (owner):

- Telegram bot token and alert recipients — needed in Phase 4.

## Measured numbers

| Metric | Target | Value | Where measured |
|---|---|---|---|
| Event-level F1, synthetic test set (Isolation Forest) | ≥ 0.85 | **0.870** (P 0.770, R 1.000) on Windows; 0.898 on Linux, the deployed bundle. Rolling z-score 0.955, STL 0.833 on both ([details](evaluation.md)) | Phase 3 `make evaluate`, test scored once |
| Event-level F1, NAB | report honestly | z-score 0.333 · Isolation Forest 0.232 (Linux 0.255) · STL 0.038 · per-series forest 0.128; 99 of 116 windows scored | Phase 3 |
| Detection delay, synthetic test (median / p95) | report | Isolation Forest 27 s / 89 min (8 of 22 degradations flagged only after they ended); z-score 26 s / 2.1 min | Phase 3 |
| Injected link down → anomaly opened (live stack) | report | 16.6–16.8 s | Phase 3 integration test |
| Inference latency, one device poll (22 series, 1 core) | report | p50 7.5 ms · p95 10.6 ms offline; live p50 7.6 ms · p95 9.9 ms | Phase 3 `make evaluate`, live stack |
| Live detection, 1 h of the compose stack (Isolation Forest) | report | 5/5 faults, 1 false-alarm event (0.10 per device-hour), delay median 25 s; bus entry → anomaly stored and published ≤ 50 ms | Phase 3 `make live-detection` |
| Alert latency p95 | < 5 s | — | Phase 4 |
| Max sustained ingestion (local, 1 writer) | ≥ 50,000 metrics/min | **~1.5 M samples/min**, p95 ingest latency 0.74 s ([details](benchmarks/README.md)) | Phase 1 local benchmark (2026-12-20); Phase 5 repeats on AWS |
| Ingest latency at the simulated fleet's rate (bus entry → commit) | report | p50 7.6 ms · p95 15 ms · p99 20 ms (10 devices, ~1,780 samples/min) | Phase 1 |
| Injected link-down → visible in TimescaleDB | report | 10–14 s (bounded by the 15 s SNMP interval) | Phase 1–2 integration test |
| API latency, dashboard requests (p95, sequential, local) | report | 15–19 ms for lists and detail; metrics 26–60 ms depending on range (1 h raw 31 ms, 7 d 5-minute 60 ms) ([details](benchmarks/README.md#api-and-live-feed-phase-2-local)) | Phase 2 `make bench-api` |
| Live push lag, Redis entry → WebSocket client | report | p50 2.1 ms · p95 4.4 ms (10 devices, 60 s); 2–4 ms through nginx | Phase 2 benchmark + integration test |
| Dashboard bundle (gzip) | report | 99 kB initial (login, overview) + 174 kB device page with ECharts, loaded on demand | Phase 2 build |
| Test coverage | ≥ 70% `backend/` and `ml/` | Phase 3: backend 96%, ml 97%, overall 94% (279 Python tests); frontend unchanged from Phase 2 (97.6% statements); 10 compose integration tests. Phase 2: backend 97%, 214 tests | Phase 2–3 |
| Backend image size | report | 675 MB (286 MB before the ML stack) | Phase 3 build |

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


### 2026-12-20 — Phase 2 (API & dashboard)

Done (branch `feat/phase-2-api-dashboard`, merged into `main`):

- Database: migration 0002 with `users`, `anomalies`, `alerts` and the read-only role
  `netsight_reader` (no access to `users`). `netsight-migrate` bootstraps the first admin
  (`NETSIGHT_BOOTSTRAP_ADMIN_*`, never overwrites an existing user) and the Grafana login
  role. Grafana now reads with that role.
- `MessageBus.tail`: reads after a cursor without a consumer group (Redis `XREAD`,
  in-memory equivalent), covered by the shared bus contract tests.
- API (`netsight-api`, FastAPI, port 8000): auth (argon2id, JWT access 15 min + refresh
  cookie 7 d with rotation, revocation via `token_version`, login throttling, ADR-0012);
  devices with live status, device detail, metrics with automatic resolution and point
  caps, anomalies, alerts, syslog, user administration; keyset pagination; `/healthz`,
  `/readyz`, `/metrics/` (request latency per route, WebSocket clients, push latency,
  drops). `WS /ws/live`: auth in the first message, per-device subscriptions, token
  renewal on the socket, one bus reader per process, bounded per-client queues.
- `netsight-seed-demo` / `make seed-demo-anomalies`: loads the simulator's fault
  schedule as `ground_truth` anomalies (idempotent upsert); the simulator now rebuilds
  its fault history for any window up to 31 days.
- Dashboard (`frontend/`, port 8081): Vite 8, React 19, TypeScript strict (5.9 —
  typescript-eslint and openapi-typescript do not support TS 7 yet), TanStack Query,
  React Router 8, ECharts 6 (core + line chart only, lazy-loaded). Pages: login, device
  overview (fleet tiles, inventory with search and status filter, recent anomalies),
  device detail (ranges 1 h–30 d, interface selector, traffic / utilization / link
  status / CPU+memory / latency / loss charts with shaded anomalies, live points for
  raw ranges, a latest/min/max table under each chart, anomaly timeline, interfaces,
  syslog). Light and dark themes from the OS setting; validated chart palette; status
  colours always with icon + label. Types generated from the OpenAPI schema.
- nginx (unprivileged) serves the build, proxies REST + WebSocket on the same origin and
  sets CSP, `X-Frame-Options`, `nosniff` and cache headers.
- Tests: API unit + database + WebSocket tests; Vitest with Testing Library and MSW
  (REST and WebSocket mocked at the network level); 4 new compose integration tests
  (dashboard headers, login → browse → refresh through nginx, live sample over the
  WebSocket, read-only role cannot read `users` or delete). `make bench-api`.
- CI: frontend job (lint, Prettier, types, tests with coverage thresholds, build,
  bundle size in the job summary), OpenAPI/types drift check, `web` image in the
  multi-arch matrix. Pre-commit runs Prettier, ESLint and `tsc` on frontend files.

Decisions taken during the phase:

- ADR-0012 (tokens). The WebSocket authenticates with its first message, never a URL
  token.
- Bucketed link status is shown as **availability %** (the average of a 0/1 series over
  a bucket), not as up/down.
- One chart per measure (never two y-axes); the In/Out and CPU/Memory pairs share a unit.
- The device page is code-split so login and the overview load without ECharts.
- Blank secrets passed by compose (`VAR: ${VAR:-}`) count as unset (bug found when the
  API first started in compose).
- After the owner's review the dashboard was translated to Spanish (see Decisions →
  Language), including ECharts month names and 24-hour times; demo anomaly summaries
  are written in Spanish too. Cost: +1 kB gzip.

Pending / known limitations:

- CI has still never run (no GitHub remote; visibility and license still open).
- Without `NETSIGHT_JWT_SECRET` in `.env`, every API restart signs everyone out (a
  random key is generated). Set it locally to keep sessions across `make up`.
- Logout clears the browser's cookie but does not revoke the refresh token server-side
  (see ADR-0012).
- The 7 d / 30 d views show ~2 days of data on a fresh stack (backfill length).
- `alerts` is empty until Phase 4; the dashboard does not show alerts yet.
- Admin user management exists in the API only (no UI page); the dashboard is read-only.

### 2026-12-21 / 23 — Phase 3 (anomaly detection)

Done (branch `feat/phase-3-detection`):

- `ml/` (`netsight-ml` package): vectorised device model (parity-tested against the
  simulator), measured the way the agent measures (whole-number counters, integer CPU
  loads, five-echo probes); three labelled splits (train / validation / test) with
  different seeds, fleets and fault parameters; rolling z-score, STL residual and an
  Isolation Forest over nine window features; rarity calibration per metric on normal
  training data; two-of-three hysteresis; event-level metric (ADR-0003) with a
  300 s tolerance and non-chaining false-alarm groups; threshold tuning on validation;
  NAB at a pinned commit with a SHA-256 manifest (MIT licence, not vendored); report
  generator and figures. `make train`, `make evaluate`, `make nab-download`.
- Protocol and frozen configuration committed **before** the test set was scored
  (`99c3ea9`); the test set was scored once (`a18c735`), and a second run on the same
  machine reproduced every number.
- `netsight-detector` worker: own consumer group created at the stream tail, baselines
  fitted from three days of database history at start-up and refitted after each UTC
  midnight, cold series retried after 15 s and then at doubling intervals up to 10
  minutes (a fit needs history up to 5 minutes before now), idempotent anomaly writes with
  Spanish summaries, `anomalies.v1` events carrying the Redis entry time of the opening
  sample (Phase 4 alert latency), Prometheus metrics on port 9104. ADR-0013.
- The simulator backfill now carries the agent's measurement noise, so baselines fitted
  on backfilled history have the live scale.
- Backend image: a `model` stage trains the bundle at build time on the build machine's
  architecture (73 s on 16 cores); compose `detector` service; Prometheus job; CI gate
  for `ml/` coverage; detector and live-detection integration checks.
- Dashboard: Spanish labels for the detector's anomaly kinds.

Decisions taken during the phase:

- Thresholds are rarities (−log10 exceedance on normal training data), one per
  detector, chosen on validation; ties go to the higher threshold.
- One Isolation Forest shared by every metric family, trained on unlabelled rows and
  calibrated on clean ones; five design iterations, all on validation, are listed in
  `docs/evaluation.md`.
- After the test results, the owner chose the rolling z-score as the online default
  (2026-12-23); `NETSIGHT_MODEL=iforest` runs the forest. ADR-0013 records why.
- NAB rows use the synthetic calibration and thresholds unchanged, plus a per-series
  forest; NAB's official score is not computed.

Pending / known limitations:

- The daily STL baseline absorbs a previous day's fault at the same hour (documented in
  `docs/evaluation.md`); fixes need a new test split to be measured honestly.
- Training is not bit-identical across operating systems (libm differences change the
  synthetic data at the last digit): see `docs/evaluation.md` for the Linux numbers.
- After an anomaly ends, window features can reopen a short follow-up anomaly online;
  Phase 4 deduplication must absorb it.
- Every metric alarms in both directions. Phase 4 rules should not notify "below normal"
  on jitter, RTT, loss or error rates (the one live false alarm was of this kind).
- Local stack note: the stack had a 4-day data gap (host asleep), so every series was
  cold after the upgrade. The gap was refilled with a one-off simulator backfill
  (2026-12-21 01:53 → 12-24 02:21, 60 s steps). After a long gap, `make clean && make up`
  is the documented way to start over (ADR-0013).
- First CI runs (2026-12-23, GitHub Actions):
  1. Every Python job failed at set-up: `astral-sh/setup-uv@v10` does not resolve, because
     the action publishes no floating major tags after v7. Pinned to `v10.4.2`.
  2. Lint, types, tests with coverage, OpenAPI, frontend and the four multi-arch images
     passed. The compose integration test failed on the two detector tests: on a
     fresh stack the detector started while the writer was still storing the backfill,
     fitted nothing, and only retried after 10 minutes. Fixed with retries after 15 s
     at doubling intervals and a history-freshness check (ADR-0013).
