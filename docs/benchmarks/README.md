# Benchmarks

## Ingestion (Phase 1, local)

`make bench-ingest` (script: [`scripts/bench_ingest.py`](../../scripts/bench_ingest.py))
measures how many samples per minute the pipeline (Redis Streams -> writer ->
TimescaleDB) sustains on the local compose stack, and the ingest latency at each rate.

### Method

- **Load:** the simulator's direct mode publishes `MetricBatch` messages (the same
  format the edge agent produces) to Redis: N synthetic devices, one batch per device
  per second, 42 samples per batch (3 device metrics, 4 interfaces x 9 metrics, 3 probe
  metrics). Values come from the same traffic model as the simulator, so they are
  unique per timestamp: nothing is skipped as a duplicate.
- **Steps:** increasing offered rates (default 60k -> 2M samples/min), 5 s warm-up (series
  creation, cache fill) excluded, then a 60 s measured window. Between steps the writer
  drains its backlog. The run stops at the first rate that is not sustained.
- **Measured from the writer itself:** committed rows (`netsight_writer_rows_total`) and
  the latency histogram `netsight_writer_ingest_latency_seconds` (from the message
  entering Redis, broker clock, to the commit of its samples), read before and after
  each window. Percentiles are interpolated inside histogram buckets, like Prometheus'
  `histogram_quantile`, so they are as precise as the bucket bounds (5 ms ... 2 s).
- **Sustained** means, over the measured window: committed >= 95% of offered, the backlog
  left in the stream <= two publishing rounds, and p95 latency < 2 s. Rounds the load
  generator could not publish on time are flagged; such a step measures the generator,
  not the pipeline, and is reported as such.
- **What it does not measure:** SNMP polling capacity (the Python SNMP responder of the
  simulator is not a load target), network latency between agent and Redis, or a
  multi-node setup. The Phase 5 load test repeats this on AWS.
- One writer process, default settings (`batch_size=500`), everything on one laptop with
  Docker Desktop (WSL 2). Results are hardware-dependent; each run writes its environment
  (CPU, Docker resources, commit) into the JSON report.

### Results — 2026-12-20 (commit `7e52d14`)

Host: Intel i5-1240P laptop (16 logical CPUs), Windows 11, Docker Desktop on WSL 2 with
16 CPUs and 8 GB RAM for containers. Load generator on the same host.

| offered / min | devices | committed / min | p50 | p95 | p99 | backlog left | result |
|---:|---:|---:|---:|---:|---:|---:|---|
| 60,480 | 24 | 62,277 | 31 ms | 48 ms | 83 ms | 0 | sustained |
| 249,480 | 99 | 251,415 | 115 ms | 148 ms | 169 ms | 0 | sustained |
| 498,960 | 198 | 501,133 | 234 ms | 328 ms | 466 ms | 0 | sustained |
| 1,000,440 | 397 | 1,003,750 | 407 ms | 618 ms | 724 ms | 0 | sustained |
| **1,499,400** | **595** | **1,507,840** | **584 ms** | **743 ms** | **914 ms** | **0** | **sustained** |
| 2,000,880 | 794 | 1,897,647 | 6.2 s | 9.6 s | 9.9 s | 5,216 | writer behind, backlog growing |

**Maximum sustained ingestion: ~1.5 million samples/min (p95 ingest latency 0.74 s)**,
about 30x the 50,000/min floor. The writer saturates between 1.5 and 2 million
samples/min; the load generator was never late, so the limit is the pipeline.

Reading the numbers:

- Committed slightly exceeds offered because the live simulated fleet (10 devices,
  ~1,700 samples/min) keeps running during the benchmark.
- Latency grows with load even while sustained: one writer process handles one batch of
  up to 500 messages (~21,000 samples) at a time, so at high rates messages wait for the
  previous insert. Running several writer consumers in the same group, or smaller
  batches, are the knobs if Phases 3–4 need lower ingest latency at high volume. At the
  simulated fleet's real rate (10 devices, ~1,780 samples/min) the ingest latency over a
  60 s window was p50 7.6 ms, p95 15 ms, p99 20 ms.
- The test devices are deleted after the run (`--keep-data` keeps them).

Raw report: [`ingest-latest.json`](ingest-latest.json).

## API and live feed (Phase 2, local)

`make bench-api` (script: [`scripts/bench_api.py`](../../scripts/bench_api.py)) measures
the latency of the requests the dashboard makes and the lag of the live WebSocket feed,
on the local compose stack with the simulated fleet running.

### Method

- **REST:** for each request, 10 warm-up calls, then 200 sequential calls timed on the
  client with one reused connection (as a browser does), straight to the API container
  (port 8000; the nginx hop of the dashboard is not included). Percentiles are nearest-rank
  over the 200 timings. The metrics requests are the device page's: 10 metrics (5 of
  them for one interface) over the dashboard's ranges, with the API's automatic
  resolution (raw ≤ 6 h, 5-minute buckets ≤ 7 d, hourly beyond) and its point caps.
- **Live:** one WebSocket client subscribed to every device for 60 s. *Client lag* is
  the time from the batch entering Redis (stream entry id, broker clock) to its arrival
  at the client; *server push* is the API's own histogram
  `netsight_api_ws_push_latency_seconds` (entry into Redis → handed to the socket),
  interpolated inside its buckets, so it is only as precise as the bucket bounds.
- **Data:** 10 simulated devices, 430 series, 1.32 million raw samples covering
  ~2 days (backfill + live), 164 seeded anomalies. The 7 d and 30 d ranges therefore
  return ~2 days of buckets; with a full month they would return more points (capped).
- **Not measured here:** concurrent users (the Phase 5 load test covers that), a cold
  database cache, or the browser's rendering time.

### Results — 2026-12-20 (commit `aeedc19`)

Same host as the ingestion benchmark (i5-1240P, Docker Desktop on WSL 2).

| Request | Resolution | Points returned | p50 | p95 | p99 | max |
|---|---|---:|---:|---:|---:|---:|
| `GET /devices` (10 devices, live status) | — | — | 12.1 ms | 16.9 ms | 18.1 ms | 20.1 ms |
| `GET /devices/{name}` | — | — | 12.8 ms | 14.9 ms | 16.1 ms | 20.2 ms |
| `GET /anomalies` (200 rows) | — | — | 15.1 ms | 18.6 ms | 56.4 ms | 83.5 ms |
| metrics, 1 hour | raw | 2,692 | 24.3 ms | 30.6 ms | 63.8 ms | 66.5 ms |
| metrics, 6 hours | raw | 5,809 | 38.5 ms | 58.9 ms | 90.0 ms | 102.4 ms |
| metrics, 24 hours | 5 min | 2,890 | 28.4 ms | 40.2 ms | 69.1 ms | 71.3 ms |
| metrics, 7 days | 5 min | 5,900 | 45.6 ms | 60.0 ms | 94.4 ms | 129.9 ms |
| metrics, 30 days | 1 hour | 500 | 18.7 ms | 26.4 ms | 34.2 ms | 40.7 ms |

| Live feed (60 s, 10 devices) | p50 | p95 | max |
|---|---:|---:|---:|
| Client lag, Redis entry → WebSocket client (100 messages) | 2.1 ms | 4.4 ms | 4.7 ms |
| Server push, Redis entry → socket (API histogram) | 2.5 ms | 4.8 ms | — |

Reading the numbers:

- Every dashboard request stays under 60 ms at p95; the slowest are the ones returning
  the most points (6 h raw, 7 d of 5-minute buckets), so the cost is in reading and
  serialising samples, not in the request handling.
- The live feed adds a few milliseconds on top of ingestion: the browser sees a sample
  about as soon as Redis has it, independently of the database write (browser rendering
  time not included).
- The integration test measures the same lag through nginx: 2–4 ms.

Raw report: [`api-latest.json`](api-latest.json).
