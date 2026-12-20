"""API benchmark: REST latency of the dashboard's requests and live push lag.

Runs against the running compose stack (``make up``, then ``make bench-api``):

* **REST:** for each request the dashboard makes (device list, device detail, anomaly
  list, and the device page's metrics request for every time range), a few warm-up
  calls and then ``--requests`` sequential calls, timed on the client (connection
  reused, as a browser does). Reports p50 / p95 / p99 / max and the points returned.
* **Live:** one WebSocket client subscribed to every device for ``--live-s`` seconds.
  The lag of each message (bus entry -> received by the client) is measured on the
  client, and the server's own ``netsight_api_ws_push_latency_seconds`` histogram
  (bus entry -> handed to the socket) is read before and after the window.

The API's clock and the broker's are the same host here, so cross-clock lag is exact
to the millisecond; on separate hosts it depends on their clock sync.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from prometheus_client.parser import text_string_to_metric_families
from websockets.asyncio.client import connect

# Same metrics as the dashboard's device page (frontend/src/api/queries.ts).
DETAIL_METRICS = [
    "if_in_bps",
    "if_out_bps",
    "if_in_util_pct",
    "if_out_util_pct",
    "if_oper_up",
    "cpu_pct",
    "mem_used_pct",
    "probe_rtt_ms",
    "probe_jitter_ms",
    "probe_loss_pct",
]
RANGES = {"1h": 1, "6h": 6, "24h": 24, "7d": 7 * 24, "30d": 30 * 24}


@dataclass
class RestResult:
    name: str
    requests: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    resolution: str | None
    points: int | None


@dataclass
class LiveResult:
    window_s: float
    messages: int
    devices: int
    client_p50_ms: float
    client_p95_ms: float
    client_max_ms: float
    server_p50_ms: float
    server_p95_ms: float


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile (no interpolation): an observed value."""
    ordered = sorted(values)
    rank = max(1, round(q * len(ordered) + 0.5))
    return ordered[min(rank, len(ordered)) - 1]


def histogram_quantile(q: float, before: dict[float, float], after: dict[float, float]) -> float:
    """Prometheus-style quantile over the increase between two scrapes."""
    bounds = sorted(after)
    counts = [after[b] - before.get(b, 0.0) for b in bounds]
    total = counts[-1] if counts else 0.0
    if total <= 0:
        return float("nan")
    rank = q * total
    previous_bound, previous_count = 0.0, 0.0
    for bound, count in zip(bounds, counts, strict=True):
        if count >= rank:
            if bound == float("inf"):
                return previous_bound
            fraction = (rank - previous_count) / (count - previous_count or 1.0)
            return previous_bound + (bound - previous_bound) * fraction
        previous_bound, previous_count = bound, count
    return previous_bound


async def push_histogram(client: httpx.AsyncClient) -> dict[float, float]:
    text = (await client.get("/metrics/")).text
    buckets: dict[float, float] = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if sample.name == "netsight_api_ws_push_latency_seconds_bucket":
                buckets[float(sample.labels["le"])] = sample.value
    return buckets


async def timed(
    client: httpx.AsyncClient, name: str, url: str, params: Any, args: argparse.Namespace
) -> RestResult:
    for _ in range(args.warmup):
        (await client.get(url, params=params)).raise_for_status()
    durations: list[float] = []
    body: dict[str, Any] = {}
    for _ in range(args.requests):
        started = time.perf_counter()
        response = await client.get(url, params=params)
        durations.append((time.perf_counter() - started) * 1000)
        response.raise_for_status()
        body = response.json()
    series = body.get("series")
    points = sum(len(s["t"]) for s in series) if isinstance(series, list) else None
    return RestResult(
        name=name,
        requests=len(durations),
        p50_ms=round(statistics.median(durations), 2),
        p95_ms=round(percentile(durations, 0.95), 2),
        p99_ms=round(percentile(durations, 0.99), 2),
        max_ms=round(max(durations), 2),
        resolution=body.get("resolution"),
        points=points,
    )


async def bench_rest(client: httpx.AsyncClient, args: argparse.Namespace) -> list[RestResult]:
    devices = (await client.get("/api/v1/devices", params={"limit": 500})).json()["items"]
    device = devices[0]["name"]
    detail = (await client.get(f"/api/v1/devices/{device}")).json()
    interface = detail["interfaces"][0]["name"]
    results = [
        await timed(client, "GET /devices (all)", "/api/v1/devices", {"limit": 500}, args),
        await timed(client, "GET /devices/{name}", f"/api/v1/devices/{device}", None, args),
        await timed(client, "GET /anomalies (200)", "/api/v1/anomalies", {"limit": 200}, args),
    ]
    for label, hours in RANGES.items():
        end = datetime.now(UTC)
        params = {
            "metric": DETAIL_METRICS,
            "interface": interface,
            "start": (end - timedelta(hours=hours)).isoformat(),
            "end": end.isoformat(),
        }
        url = f"/api/v1/devices/{device}/metrics"
        results.append(await timed(client, f"GET metrics {label}", url, params, args))
    return results


async def bench_live(client: httpx.AsyncClient, token: str, args: argparse.Namespace) -> LiveResult:
    url = args.base_url.replace("http", "ws", 1) + "/api/v1/ws/live"
    before = await push_histogram(client)
    lags: list[float] = []
    devices: set[str] = set()
    async with connect(url) as socket:
        await socket.send(json.dumps({"type": "auth", "token": token}))
        await socket.send(json.dumps({"type": "subscribe", "devices": "*"}))
        deadline = time.monotonic() + args.live_s
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                raw = await asyncio.wait_for(socket.recv(decode=True), timeout=remaining)
            except TimeoutError:
                break
            message = json.loads(raw)
            if message.get("type") == "metrics":
                lags.append(time.time() * 1000 - message["ingested_at_ms"])
                devices.add(message["device"])
    after = await push_histogram(client)
    if not lags:
        msg = "no live messages received"
        raise RuntimeError(msg)
    return LiveResult(
        window_s=args.live_s,
        messages=len(lags),
        devices=len(devices),
        client_p50_ms=round(statistics.median(lags), 1),
        client_p95_ms=round(percentile(lags, 0.95), 1),
        client_max_ms=round(max(lags), 1),
        server_p50_ms=round(histogram_quantile(0.5, before, after) * 1000, 2),
        server_p95_ms=round(histogram_quantile(0.95, before, after) * 1000, 2),
    )


def environment() -> dict[str, object]:
    def run(*cmd: str) -> str:
        try:
            return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return "unknown"

    return {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": run("git", "rev-parse", "--short", "HEAD"),
        "host_os": platform.platform(),
        "host_cpu": platform.processor() or platform.machine(),
        "host_logical_cpus": os.cpu_count(),
        "docker": run("docker", "info", "--format", "{{.NCPU}} CPUs, {{.MemTotal}} bytes RAM"),
    }


async def main(args: argparse.Namespace) -> int:
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30) as client:
        login = await client.post(
            "/api/v1/auth/login", json={"username": args.user, "password": args.password}
        )
        login.raise_for_status()
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        rest = await bench_rest(client, args)
        print(f"{'request':<24}{'p50':>9}{'p95':>9}{'p99':>9}{'max':>9}  resolution  points")
        for r in rest:
            print(
                f"{r.name:<24}{r.p50_ms:>7.1f}ms{r.p95_ms:>7.1f}ms{r.p99_ms:>7.1f}ms"
                f"{r.max_ms:>7.1f}ms  {r.resolution or '-':<10}  {r.points or '-'}"
            )
        live = await bench_live(client, token, args)
        print(
            f"live: {live.messages} messages from {live.devices} devices in {live.window_s:.0f}s;"
            f" client lag p50 {live.client_p50_ms} ms, p95 {live.client_p95_ms} ms,"
            f" max {live.client_max_ms} ms; server push p50 {live.server_p50_ms} ms,"
            f" p95 {live.server_p95_ms} ms"
        )
    report = {
        "environment": environment(),
        "parameters": {
            k: v.as_posix() if isinstance(v, Path) else v
            for k, v in vars(args).items()
            if k != "password"
        },
        "rest": [asdict(r) for r in rest],
        "live": asdict(live),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {args.output}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--user", default=os.environ.get("NETSIGHT_ADMIN_USER", "admin"))
    parser.add_argument("--password", default=os.environ.get("NETSIGHT_ADMIN_PASSWORD", "netsight"))
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--warmup", type=int, default=10)
    parser.add_argument("--live-s", type=float, default=60.0)
    parser.add_argument("--output", type=Path, default=Path("docs/benchmarks/api-latest.json"))
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
