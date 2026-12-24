# NetSight — Architecture

> **Status: accepted (Phase 0, 2026-12-18).** Decisions are recorded as ADRs in
> [`docs/adr/`](adr/README.md). Numbers (retention, intervals, batch sizes) are starting
> points to be validated by measurement, not claims.

## 1. Goals and non-goals

**Goals (MVP, Phases 1–4 + basic docs)**

- Collect SNMP metrics (interface traffic, errors, oper status, CPU, memory, uptime),
  syslog, and ICMP/TCP latency and packet loss from network devices.
- Move samples through a broker-agnostic ingestion pipeline into TimescaleDB.
- Detect anomalies online (traffic spikes, intermittent link drops, gradual degradation)
  with models whose quality is measured with an event-level metric on a held-out
  synthetic set **and** on the public NAB benchmark.
- Send contextual alerts (Telegram, email) with deduplication, cooldown and a chart.
- Real-time web dashboard.
- Everything runs locally with `docker compose up` on simulated devices.

**Non-goals (for now)**

- AWS deployment, LSTM autoencoder, S3/Parquet archival → extensions (Phase 3b / 5).
- Multi-tenancy, RBAC beyond a single role, HA of the broker/database.
- Anomaly detection on syslog text (syslog only adds context to alerts).
- Running inference on the Raspberry Pi (the edge only collects and forwards).

## 2. System overview

```mermaid
flowchart LR
    subgraph edge["Edge: Docker or Raspberry Pi (arm64)"]
        dev["Real network devices"]
        sim["Device simulator<br/>SNMP agent, syslog sender,<br/>UDP echo, fault injection"]
        agent["netsight-agent<br/>SNMP poller, ICMP/TCP prober,<br/>syslog listener"]
    end

    subgraph bus["MessageBus (Redis Streams implementation)"]
        streams[("metrics.v1<br/>syslog.v1<br/>anomalies.v1")]
    end

    subgraph core["Core services (backend/)"]
        writer["ingest-writer"]
        detector["detector<br/>(online inference)"]
        alerter["alerter<br/>(rules, dedup, cooldown)"]
        api["FastAPI<br/>REST + WebSocket"]
    end

    db[("PostgreSQL + TimescaleDB<br/>hypertables, continuous aggregates")]
    models[("Model artifacts<br/>trained and evaluated in ml/")]
    ui["React dashboard"]
    notify["Telegram, Email<br/>(SMTP local / SES in AWS)"]
    obs["Prometheus + Grafana<br/>(self-monitoring)"]

    dev -- "SNMP, syslog, ICMP/TCP" --> agent
    sim -- "SNMP, syslog, TCP" --> agent
    agent -- "publish batches" --> streams
    streams --> writer
    writer --> db
    streams --> detector
    models -. "load at startup" .-> detector
    detector -- "anomaly rows" --> db
    detector -- "anomaly events" --> streams
    streams --> alerter
    alerter --> notify
    alerter -- "alert rows" --> db
    db --> api
    streams -- "live tail" --> api
    api <--> ui
    core -. "/metrics" .-> obs
    agent -. "/metrics" .-> obs
```

Key property: **the detection path does not wait for the storage path.** The writer and
the detector are independent consumer groups on the same stream, so a slow database
write never delays an alert, and the alert-latency budget (< 5 s p95) only covers
bus → detector → alerter → notifier.

## 3. Components

| Component | Location | Runs on | Responsibility |
|---|---|---|---|
| `netsight-agent` | `collectors/` | Docker, Raspberry Pi (arm64) | One asyncio process with pluggable collectors (SNMP poller, ICMP/TCP prober, UDP syslog listener). YAML config validated with Pydantic. Computes rates from counters at the edge (handles Counter64 wrap and device reboots via `sysUpTime`). Bounded in-memory buffer when the bus is unreachable. |
| `netsight-simulator` | `collectors/` | Docker (dev/demo only) | Virtual devices with daily traffic pattern + noise and injectable faults. Speaks real protocols (see §6). Writes a ground-truth fault log used to measure detection delay. |
| `ingest-writer` | `backend/` | Docker | Consumes `metrics.v1` / `inventory.v1` / `syslog.v1` and writes to TimescaleDB with set-based `INSERT ... SELECT unnest(...) ON CONFLICT DO NOTHING` (asyncpg). Idempotent on `(series_id, ts)`. |
| `detector` | `backend/` (uses `ml/`) | Docker (never on the Pi) | Keeps a per-series ring buffer, computes the **same** features as offline training (imported from `netsight_ml`), scores, applies hysteresis to open/update/close anomaly events, publishes to `anomalies.v1`. Measures inference latency. |
| `alerter` | `backend/` | Docker | Rule engine (scope, severity, min duration), dedup key + cooldown, renders a PNG chart, adds nearby syslog lines as context, sends via Telegram / SMTP. Measures alert latency. |
| `api` | `backend/` | Docker | FastAPI: JWT auth, REST (pagination + filters), WebSocket live feed (tails the streams without a consumer group so every API replica sees every message). |
| `frontend` | `frontend/` | nginx (static) | React + TS + Vite, TanStack Query, ECharts. Login, device overview, device detail with charts, anomaly timeline. |
| Observability | `deploy/` | Docker | Prometheus scrapes every service; provisioned Grafana dashboards for pipeline throughput, consumer lag, write/inference/alert latency. JSON logs (structlog). |
| Mail catcher | `deploy/` | Docker (local only) | Mailpit as the local SMTP server, with a web UI to show the emails in the demo. |

`backend/` ships **one image** with several entry points (`api`, `ingest-writer`,
`detector`, `alerter`) to keep builds and dependency sets simple.

### API and live feed

*(implemented in Phase 2: `backend/src/netsight_backend/api/`, `frontend/`)*

| Endpoint (under `/api/v1`) | Purpose |
|---|---|
| `POST /auth/login`, `/auth/refresh`, `/auth/logout`, `/auth/password`, `GET /auth/me` | Sessions (ADR-0012) |
| `GET /devices` | Inventory with live status (`up` / `down` / `stale`), latest CPU, memory, RTT, loss, interfaces up, open anomalies; search, status filter |
| `GET /devices/{name}` | Detail with interfaces and their latest traffic |
| `GET /devices/{name}/metrics` | Up to 20 metrics over `[start, end)`, columnar (`t[]`, `v[]`, `min[]`, `max[]`); resolution `auto` picks raw (≤ 6 h), 5-minute (≤ 7 d) or hourly buckets |
| `GET /anomalies`, `/alerts`, `/syslog` | Filters (device, severity, state, source, time overlap, text) |
| `GET/POST/PATCH /users` | Administration (admin role) |
| `WS /ws/live` | Live metric batches per subscribed device |
| `GET /healthz`, `/readyz`, `/metrics/` | Liveness, readiness (database + bus), Prometheus |

- **Pagination:** keyset cursors (opaque base64 of the last row's sort key), never
  `OFFSET`, so pages stay consistent while new rows arrive.
- **Status:** a device is `stale` when its last `snmp_up` sample is older than
  `NETSIGHT_STALE_AFTER_S` (120 s), `down` when that sample is 0, `up` otherwise; the
  latest values come from one lateral query bounded to the last 10 minutes.
- **Live feed:** each API process runs one `LiveHub` that reads `metrics.v1` with
  `MessageBus.tail` (no consumer group, so every replica sees every message) only while
  at least one client is connected, decodes each batch once and fans it out to the
  subscribed clients. Each client has a bounded queue (1,000 messages) that drops the
  oldest message when full, so a slow browser never slows the others. Push latency and
  drops are exported as Prometheus metrics.
- **Contract:** the frontend's TypeScript types are generated from the API's OpenAPI
  schema (`make api-types`); CI fails if the committed types drift from the API.
- **Serving:** nginx serves the built dashboard and proxies `/api` (REST and WebSocket)
  on the same origin, so the refresh cookie stays first-party and no CORS is needed.

## 4. Message bus

Producers and consumers only see this interface (in the shared package
`netsight_common.bus`); Redis is one implementation, an in-memory one is used in
unit tests, and Kafka/MQTT can be added later without touching callers.

```python
class MessageBus(Protocol):
    async def publish(self, topic: str, payload: bytes) -> str: ...
    def consume(
        self, topic: str, group: str, consumer: str, *, max_batch: int, block_ms: int
    ) -> AsyncIterator[Sequence[Delivery]]: ...
    async def ack(self, topic: str, group: str, ids: Sequence[str]) -> None: ...
    def tail(self, topic: str) -> AsyncIterator[Delivery]: ...  # broadcast, no group
```

- **Semantics:** at-least-once. Consumers are idempotent (DB upserts keyed by
  `(series_id, ts)`; anomaly/alert events keyed by event id).
- **Redis implementation:** `XADD ... MAXLEN ~ N` (bounded memory), `XREADGROUP BLOCK`,
  `XACK`, `XAUTOCLAIM` to recover messages from crashed consumers, dead-letter stream
  after N deliveries. Consumer lag exported to Prometheus.
- **Payloads:** Pydantic v2 models, versioned by topic name (`metrics.v1`), JSON encoded.
  One message = one **batch** of samples from one poll of one device (amortises
  per-message overhead; the 50 k metrics/min floor is ~833 samples/s, i.e. a few dozen
  messages/s). Switch to msgpack only if the load test shows JSON is the bottleneck.

## 5. Storage (TimescaleDB)

*(implemented in Phase 1: `backend/src/netsight_backend/db/migrations/versions/0001_initial_schema.py`)*

- **Narrow sample table with a series dictionary**: `series(id, device_id,
  interface_id?, metric)` with `UNIQUE NULLS NOT DISTINCT (device_id, interface_id,
  metric)`, and hypertable `samples(series_id int, ts timestamptz, value double
  precision)`, primary key `(series_id, ts)`. Small rows, any metric without schema
  changes, natural fit for per-series models. Units are derived from the metric name
  (`netsight_common.metrics.UNITS`), not stored per row. No foreign key from `samples`
  to `series` (it would cost a lookup per inserted row).
- Chunk interval 1 day; compression after 3 days (`segmentby series_id`,
  `orderby ts DESC`); raw retention 30 days.
- Real-time continuous aggregates `samples_5m` (from raw) and `samples_1h` (hierarchical,
  from `samples_5m`) with avg/min/max/sum/count; retention 180 days and 2 years. Their
  refresh window starts 8 days back so a backfill is materialised too. The API picks
  the resolution from the requested range (≤ 6 h raw, ≤ 7 d 5-minute, otherwise 1-hour).
- `syslog_events` hypertable (ts, received_at, device, agent, source IP, facility,
  severity, app, message), 7-day chunks, compressed after 7 days, 30 days retention.
- Relational tables: `devices`, `interfaces`, `series` (Phase 1); `users` (argon2id
  hashes, `admin` / `viewer` roles, `token_version` for revocation), `anomalies` (one row
  per event: device, interface, metric, kind, severity, score, start/end, `source` =
  `detector` or `ground_truth`, unique `(source, external_id)`) and `alerts` (Phase 2
  schema, filled from Phase 4); `alert_rules` and `notifications` come with Phase 4.
- A `NOLOGIN` role `netsight_reader` has `SELECT` on the data tables but not on `users`;
  `netsight-migrate` creates a login role in it for Grafana (read-only dashboards).
- Migrations with Alembic (async engine); Timescale-specific DDL (hypertables, policies,
  aggregates) as explicit SQL inside migrations. `netsight-migrate` waits for the
  database and upgrades to head; it runs as a one-shot compose service.
- **Write path:** set-based `INSERT ... SELECT unnest(...) ON CONFLICT DO NOTHING`, so a
  redelivered batch is harmless. Device/interface/series ids are cached in the writer
  and expire every 10 minutes, so deleted devices never receive rows under stale ids.
- **AWS (Phase 5):** self-managed `timescale/timescaledb` on EC2 + EBS gp3, **not RDS**
  (RDS does not support the TimescaleDB extension) — ADR-0002.

## 6. Device simulator

The simulator exercises the **real** agent code paths:

- An SNMP agent (pysnmp command responder, v2c and v3) serving IF-MIB,
  HOST-RESOURCES-MIB and SNMPv2-MIB values for N virtual devices. Counters are the
  integral of the simulated rate, so the agent's rate/wrap logic is tested for real.
- Syslog messages over UDP (e.g. `LINK-3-UPDOWN` during flapping).
- A UDP echo endpoint per virtual device (RFC 862) with injected delay / drops, so the
  prober measures latency and loss end to end (a TCP handshake is answered by the
  kernel, so delay and loss could not be injected into it). (ICMP cannot be faked without `tc netem`;
  ICMP stays supported for real devices.)
- Faults: link down, saturation, packet loss, flapping, gradual degradation —
  scheduled from a seed and also triggerable through a small HTTP control API
  (useful for the demo video).
- A **direct mode** that publishes straight to the bus, used for load testing
  (pipeline capacity, not SNMP responder capacity).

The traffic and fault models live in the shared package (`netsight_common.synth`),
so the online simulator and the offline labelled dataset generator in `ml/` use the
same generative process, with different seeds and parameters for train vs test.

## 7. Anomaly detection

Full protocol, configuration and results: [`docs/evaluation.md`](evaluation.md).

- Baselines: rolling z-score (one hour) and the STL residual against a daily baseline
  refitted every UTC midnight. Main model: one Isolation Forest over nine window
  features normalised by each series' baseline (residual, its short and long means,
  volatility, level change, share of exceedances, state flips, rolling z, time of day).
- Scores become a **rarity** (−log10 of how often normal training data scores as high),
  calibrated per metric, so one threshold per detector means the same for every metric.
  An anomaly opens when two of the last three samples exceed it and closes after four
  quiet samples.
- **Event-level evaluation** (ADR-0003): a fault is detected if an anomaly opens on an
  affected series within `[start, end + 300 s]`; other openings are grouped into
  false-positive events. Detection delay = first opening − true start.
- Train, validation and test synthetic sets use different seeds **and** fault
  parameters; thresholds are chosen on validation; the test set is scored once.
- NAB is downloaded at evaluation time at a pinned commit, checked against a SHA-256
  manifest and **not vendored** (MIT licence; the repository stays the source of the
  data). Its result is reported whatever it is.
- Online, `netsight-detector` runs the same code one poll at a time (ADR-0013).
- `make evaluate` reproduces every number in `docs/evaluation.md`.

## 8. Timestamps and latency definitions

| Timestamp | Taken by | Meaning |
|---|---|---|
| `sampled_at` | agent | When the device value was read |
| `t_in` | Redis (stream entry id) | Sample enters the pipeline (server clock, no agent clock skew) |
| `detected_at` | detector | Anomaly event opened |
| `notified_at` | alerter | Notification accepted by Telegram API / SMTP server |

- **Alert latency** = `notified_at − t_in` of the sample that triggered the anomaly.
  Target p95 < 5 s. Exported as a Prometheus histogram.
- **Detection delay** = timestamp of the first sample flagged − true fault start
  (ground truth from the simulator fault log / labelled dataset). Reported separately.
- **Inference latency** = time to compute features + score one batch, per batch size.

## 9. Deployment views

- **Local:** a root `compose.yaml` that includes `deploy/compose.yaml`, so
  `docker compose up` from the repo root starts everything (simulator, agent, Redis,
  TimescaleDB, workers, API, frontend, Mailpit, Prometheus, Grafana).
- **Edge:** the agent image alone on a Raspberry Pi (arm64), pointed at a remote bus.
- **AWS (Phase 5, extension):** economic variant (one t4g EC2 with compose) and
  "production" variant (ECS for stateless services + EC2/EBS for Timescale). Graviton
  and the Pi are both arm64, so the multi-arch images serve both.

## 10. Repository layout (proposed)

```
.
├── CLAUDE.md
├── README.md
├── pyproject.toml          # uv workspace root + shared ruff/mypy/pytest config
├── uv.lock
├── compose.yaml            # includes deploy/compose.yaml
├── Makefile                # thin wrappers: up, down, test, lint, evaluate, ...
├── .env.example
├── .pre-commit-config.yaml
├── .gitattributes          # LF line endings (Windows host, Linux containers)
├── libs/
│   └── common/             # netsight_common: message schemas, MessageBus + Redis/in-memory,
│                           # logging/metrics helpers, synth (traffic + fault models)
├── collectors/             # netsight_agent + netsight_simulator, Dockerfile, example YAML
├── backend/                # netsight_backend: api/, db/, workers/; alembic/; Dockerfile
├── ml/                     # netsight_ml: features, models, evaluation, NAB; notebooks/
├── frontend/               # React + TS + Vite
├── infra/terraform/        # empty until Phase 5
├── deploy/                 # compose.yaml, prometheus/, grafana/ provisioning
├── docs/                   # architecture.md, adr/, evaluation.md, PROGRESS.md
└── .github/workflows/
```

Each Python directory is a member of one **uv workspace** with its own
`pyproject.toml`, `src/` layout and `tests/`. The only addition to the structure in
`CLAUDE.md` is `libs/common/`: the agent must stay lightweight for the Pi (no FastAPI or
SQLAlchemy), so the code shared by agent, simulator, backend and ml lives there.

## 11. Key decisions → ADRs

| # | Decision | Status |
|---|---|---|
| [0001](adr/0001-redis-streams-behind-messagebus.md) | Redis Streams behind a `MessageBus` interface, at-least-once + idempotent consumers | accepted |
| [0002](adr/0002-timescaledb-self-managed-not-rds.md) | TimescaleDB self-managed on EC2 + EBS gp3, not RDS | accepted |
| [0003](adr/0003-event-level-evaluation-metric.md) | Event-level precision/recall/F1 with an explicit tolerance window | accepted |
| [0004](adr/0004-narrow-samples-hypertable.md) | Narrow `samples` hypertable + `series` dictionary | accepted |
| [0005](adr/0005-single-edge-agent.md) | Single edge agent with pluggable collectors; rates computed at the edge | accepted |
| [0006](adr/0006-simulator-real-protocols.md) | Simulator speaks real protocols (SNMP/syslog/TCP) + direct mode for load tests | accepted |
| [0007](adr/0007-uv-workspace-monorepo.md) | uv workspace monorepo with a shared `libs/common` package | accepted |
| [0008](adr/0008-detection-independent-from-storage.md) | Detection path independent from the storage write path | accepted |
| [0009](adr/0009-email-via-smtp-everywhere.md) | Email through SMTP everywhere (Mailpit locally, SES SMTP interface in AWS) | accepted |
| [0010](adr/0010-echarts-for-time-series.md) | ECharts for time-series charts (large series, zoom) | accepted |
| [0011](adr/0011-defer-parquet-archival.md) | S3/Parquet archival deferred to Phase 5 | accepted |
| [0012](adr/0012-jwt-access-and-refresh-tokens.md) | Short-lived JWT access tokens in memory, refresh token in an HttpOnly cookie | accepted |

Tooling defaults: Python 3.12 (`requires-python = ">=3.12,<3.13"`), uv, ruff (lint +
format), mypy `--strict` (pydantic and SQLAlchemy 2 typing), pytest + pytest-asyncio +
coverage (≥ 70 % in `backend/` and `ml/`), TypeScript `strict`, ESLint, Prettier, Vitest,
pre-commit, Conventional Commits.
