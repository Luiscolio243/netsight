"""Ingestion benchmark: maximum sustained samples/min and ingest latency percentiles.

Runs against the running compose stack (``make up``, then ``make bench-ingest``). It
publishes synthetic device batches (the simulator's direct mode, the same message
format the agent produces) to Redis at increasing rates, and reads the writer's own
Prometheus counters and latency histogram before and after each step.

A step is *sustained* when, over the measured window:

* the writer committed at least 95% of the offered samples,
* the backlog left in the stream is at most two publishing rounds, and
* the p95 ingest latency (bus entry -> commit) is below ``--max-p95-s``.

The generator flags rounds it could not publish on time; a step with late rounds is
reported as generator-limited rather than as a pipeline result. Steps stop at the first
rate that is not sustained. Test devices are deleted afterwards unless ``--keep-data``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
import httpx
from prometheus_client.parser import text_string_to_metric_families
from redis.asyncio import Redis

from netsight_collectors.simulator.cli import load
from netsight_common.bus import RedisStreamsBus
from netsight_common.schemas import Topic

SAMPLES_PER_BATCH = 42  # 3 device + 4 interfaces x 9 + 3 probe metrics
GROUP = "writer"


@dataclass
class Scrape:
    inserted: float
    buckets: dict[float, float]  # cumulative count per upper bound (inf included)


@dataclass
class StepResult:
    offered_per_min: int
    devices: int
    window_s: float
    written_per_min: float
    p50_s: float
    p95_s: float
    p99_s: float
    backlog_messages: int
    late_rounds: int
    sustained: bool
    note: str


async def scrape(client: httpx.AsyncClient, url: str) -> Scrape:
    text = (await client.get(url)).text
    inserted = 0.0
    buckets: dict[float, float] = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if (
                sample.name == "netsight_writer_rows_total"
                and sample.labels.get("table") == "samples"
                and sample.labels.get("result") == "inserted"
            ):
                inserted = sample.value
            elif (
                sample.name == "netsight_writer_ingest_latency_seconds_bucket"
                and sample.labels.get("topic") == Topic.METRICS
            ):
                buckets[float(sample.labels["le"])] = sample.value
    return Scrape(inserted=inserted, buckets=buckets)


def quantile(q: float, before: dict[float, float], after: dict[float, float]) -> float:
    """``histogram_quantile`` over the increase between two scrapes (linear in a bucket)."""
    bounds = sorted(after)
    counts = [after[b] - before.get(b, 0.0) for b in bounds]
    total = counts[-1]
    if total <= 0:
        return float("nan")
    rank = q * total
    previous_bound, previous_count = 0.0, 0.0
    for bound, count in zip(bounds, counts, strict=True):
        if count >= rank:
            if bound == float("inf"):
                return previous_bound  # beyond the last finite bucket: report its bound
            fraction = (rank - previous_count) / (count - previous_count or 1.0)
            return previous_bound + (bound - previous_bound) * fraction
        previous_bound, previous_count = bound, count
    return previous_bound


async def backlog(redis: Redis) -> int:
    for group in await redis.xinfo_groups(Topic.METRICS):
        name = group["name"]
        if (name.decode() if isinstance(name, bytes) else name) == GROUP:
            lag = group.get("lag") or 0
            return int(lag) + int(group.get("pending") or 0)
    return 0


async def drain(redis: Redis, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if await backlog(redis) == 0:
            return True
        await asyncio.sleep(1.0)
    return False


async def run_step(
    rate: int,
    args: argparse.Namespace,
    *,
    bus: RedisStreamsBus,
    redis: Redis,
    client: httpx.AsyncClient,
    prefix: str,
) -> StepResult:
    devices = max(1, round(rate * args.interval_s / (SAMPLES_PER_BATCH * 60)))
    offered = round(devices * SAMPLES_PER_BATCH * 60 / args.interval_s)
    generator = asyncio.create_task(
        load(
            bus,
            devices=devices,
            interfaces=4,
            interval_s=args.interval_s,
            duration_s=args.warmup_s + args.step_s,
            seed=args.seed,
            name_prefix=f"{prefix}-{rate}",
        )
    )
    await asyncio.sleep(args.warmup_s)  # series creation and cache warm-up are excluded
    before = await scrape(client, args.writer_metrics)
    started = time.monotonic()
    result = await generator
    after = await scrape(client, args.writer_metrics)
    window = time.monotonic() - started
    left = await backlog(redis)

    written = (after.inserted - before.inserted) / window * 60
    p50, p95, p99 = (quantile(q, before.buckets, after.buckets) for q in (0.5, 0.95, 0.99))
    late = int(result["late_rounds"])
    reasons = []
    if written < 0.95 * offered:
        reasons.append("writer behind")
    if left > 2 * devices:
        reasons.append("backlog growing")
    if not p95 < args.max_p95_s:
        reasons.append("p95 too high")
    if late:
        reasons.append("generator late (result limited by the load generator)")
    return StepResult(
        offered_per_min=offered,
        devices=devices,
        window_s=round(window, 1),
        written_per_min=round(written),
        p50_s=round(p50, 4),
        p95_s=round(p95, 4),
        p99_s=round(p99, 4),
        backlog_messages=left,
        late_rounds=late,
        sustained=not reasons,
        note=", ".join(reasons) or "ok",
    )


async def cleanup(database_url: str, prefix: str) -> None:
    connection = await asyncpg.connect(database_url)
    try:
        pattern = f"{prefix}-%"
        await connection.execute(
            "DELETE FROM samples WHERE series_id IN (SELECT se.id FROM series se "
            "JOIN devices d ON d.id = se.device_id WHERE d.name LIKE $1)",
            pattern,
        )
        await connection.execute("DELETE FROM devices WHERE name LIKE $1", pattern)
    finally:
        await connection.close()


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
    prefix = f"bench{uuid.uuid4().hex[:6]}"
    redis = Redis.from_url(args.redis_url, decode_responses=False, protocol=2)
    bus = RedisStreamsBus(redis)
    results: list[StepResult] = []
    async with httpx.AsyncClient(timeout=10) as client:
        try:
            await scrape(client, args.writer_metrics)
        except httpx.HTTPError as exc:
            print(f"writer metrics not reachable at {args.writer_metrics}: {exc}. Run `make up`.")
            return 2
        if not await drain(redis, 120):
            print("the writer still has a backlog before starting; wait and retry")
            return 2
        try:
            for rate in args.rates:
                print(f"step {rate:>10,} samples/min ...", flush=True)
                step = await run_step(
                    rate, args, bus=bus, redis=redis, client=client, prefix=prefix
                )
                results.append(step)
                print(
                    f"  written {step.written_per_min:>12,.0f}/min  p95 {step.p95_s * 1000:7.1f} ms"
                    f"  backlog {step.backlog_messages:>6}  -> {step.note}",
                    flush=True,
                )
                await drain(redis, args.drain_timeout_s)
                if not step.sustained:
                    break
        finally:
            if not args.keep_data:
                print("deleting benchmark devices ...", flush=True)
                await cleanup(args.database_url, prefix)
            await redis.aclose()

    sustained = [r for r in results if r.sustained]
    report = {
        "environment": environment(),
        "parameters": {k: v for k, v in vars(args).items() if k not in {"database_url", "output"}},
        "steps": [asdict(r) for r in results],
        "max_sustained_samples_per_min": max((r.written_per_min for r in sustained), default=0),
        "p95_at_max_sustained_s": max(sustained, key=lambda r: r.written_per_min).p95_s
        if sustained
        else None,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")

    print("\n| offered/min | devices | written/min | p50 | p95 | p99 | backlog | result |")
    print("|---:|---:|---:|---:|---:|---:|---:|---|")
    for r in results:
        print(
            f"| {r.offered_per_min:,} | {r.devices} | {r.written_per_min:,.0f} | "
            f"{r.p50_s * 1000:.0f} ms | {r.p95_s * 1000:.0f} ms | {r.p99_s * 1000:.0f} ms | "
            f"{r.backlog_messages} | {r.note} |"
        )
    print(f"\nmax sustained: {report['max_sustained_samples_per_min']:,} samples/min")
    print(f"report written to {args.output}")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--redis-url", default="redis://127.0.0.1:6380/0")
    parser.add_argument("--writer-metrics", default="http://127.0.0.1:9103/metrics")
    parser.add_argument(
        "--database-url", default="postgresql://netsight:netsight@127.0.0.1:5434/netsight"
    )
    parser.add_argument(
        "--rates",
        type=lambda s: [int(x) for x in s.split(",")],
        default=[60_000, 250_000, 500_000, 1_000_000, 1_500_000, 2_000_000],
        help="comma-separated samples/min to offer, in increasing order",
    )
    parser.add_argument("--step-s", type=float, default=60.0)
    parser.add_argument("--warmup-s", type=float, default=5.0)
    parser.add_argument("--interval-s", type=float, default=1.0)
    parser.add_argument("--drain-timeout-s", type=float, default=180.0)
    parser.add_argument("--max-p95-s", type=float, default=2.0)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--keep-data", action="store_true")
    parser.add_argument("--output", type=Path, default=Path("docs/benchmarks/ingest-latest.json"))
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
