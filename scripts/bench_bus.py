"""How long can the writer be down before metrics are lost? (ADR-0001)

Starts a disposable Redis with the memory limit of the compose stack, publishes metrics
through the real bus with nobody reading them, and stops when the stream drops its first
message. What fits by then, divided by the messages per minute of each scenario, is the
outage the stream tolerates. Redis is removed at the end; the running stack is not used.

Scenarios:

* the simulated fleet of the compose stack: 10 devices with an SNMP poll every 15 s and a
  probe every 10 s, and
* the ingestion target, 50,000 metrics/min, in batches of 42 samples like ``bench_ingest``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from redis.asyncio import Redis

from netsight_collectors.simulator.samples import state_to_samples
from netsight_common.bus import RedisStreamsBus, StreamBudgets
from netsight_common.schemas import MetricBatch, Topic, encode
from netsight_common.synth import DeviceModel, make_fleet
from netsight_common.timeutil import from_epoch

IMAGE = "redis:8.12.2-alpine"
DEVICES = 10
PROBE_METRICS = ("probe_rtt_ms", "probe_jitter_ms", "probe_loss_pct")
PUBLISH_BATCH = 500  # the agent's largest batch


@dataclass
class Result:
    scenario: str
    messages_per_min: float
    messages_kept: int
    bytes_per_message: int
    tolerated_min: float
    redis_used_pct: float


def payloads(*, probes: bool) -> list[bytes]:
    """One hour of a fleet of ``DEVICES``: SNMP polls only, or polls and probes."""
    models = [DeviceModel(s, seed=7) for s in make_fleet(DEVICES, seed=7, interfaces_per_device=4)]
    start = 1_798_000_000
    out = []
    for t in range(start, start + 3600, 5):
        for model in models:
            samples = state_to_samples(model.spec, model.state_at(t))
            probe = [s for s in samples if s.metric in PROBE_METRICS]
            poll = [s for s in samples if s.metric not in PROBE_METRICS]
            due = []
            if not probes:
                due = [samples]
            else:
                if t % 15 == 0:
                    due.append(poll)
                if t % 10 == 0:
                    due.append(probe)
            out += [
                encode(
                    MetricBatch(
                        device=model.spec.name,
                        ts=from_epoch(t + 0.123456),
                        source="snmp",
                        agent="edge-sim-01",
                        samples=tuple(batch),
                    )
                )
                for batch in due
            ]
    return out


async def measure(url: str, scenario: str, messages: list[bytes], per_min: float) -> Result:
    redis = Redis.from_url(url, protocol=2)
    bus = RedisStreamsBus(redis)
    try:
        for group in ("writer", "detector"):
            await bus.ensure_group(Topic.METRICS, group)
        first = None
        while True:
            for i in range(0, len(messages), PUBLISH_BATCH):
                ids = await bus.publish_many(Topic.METRICS, messages[i : i + PUBLISH_BATCH])
                first = first or ids[0]
                _, oldest = await bus.tail(Topic.METRICS, "0-0", count=1, block_ms=0)
                if oldest[0].id != first:
                    break
            else:
                continue
            break
        kept = int(await redis.xlen(Topic.METRICS))
        used = int(await redis.memory_usage(Topic.METRICS) or 0)
        memory = await redis.info("memory")
    finally:
        await bus.close()
    return Result(
        scenario=scenario,
        messages_per_min=round(per_min, 1),
        messages_kept=kept,
        bytes_per_message=round(used / kept),
        tolerated_min=round(kept / per_min, 1),
        redis_used_pct=round(100 * memory["used_memory"] / memory["maxmemory"], 1),
    )


def start_redis(name: str, max_memory_mb: int) -> str:
    command = ["docker", "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::6379", IMAGE]
    command += ["redis-server", "--save", "", "--maxmemory", f"{max_memory_mb}mb"]
    subprocess.run(command, check=True, capture_output=True)
    port = subprocess.run(
        ["docker", "port", name, "6379"], check=True, capture_output=True, text=True
    ).stdout.split(":")[-1]
    return f"redis://127.0.0.1:{int(port)}/0"


async def run(urls: list[str], loads: list[tuple[str, list[bytes], float]]) -> list[Result]:
    pairs = zip(urls, loads, strict=True)
    return await asyncio.gather(*(measure(url, *load) for url, load in pairs))


def main(args: argparse.Namespace) -> None:
    fleet, target = payloads(probes=True), payloads(probes=False)
    samples_per_batch = len(json.loads(target[0])["samples"])
    loads = [
        (f"{DEVICES} simulated devices", fleet, len(fleet) / 60),
        ("50,000 metrics/min", target, 50_000 / samples_per_batch),
    ]
    names = [f"netsight-bench-bus-{i}" for i in range(len(loads))]
    try:
        urls = [start_redis(name, args.max_memory_mb) for name in names]
        time.sleep(1)  # the servers start listening
        started = time.monotonic()
        results = asyncio.run(run(urls, loads))
        seconds = round(time.monotonic() - started, 1)
    finally:
        for name in names:
            subprocess.run(["docker", "stop", "-t", "1", name], check=False, capture_output=True)
    for r in results:
        print(
            f"{r.scenario}: {r.messages_kept:,} messages kept ({r.bytes_per_message} B each), "
            f"{r.messages_per_min}/min -> {r.tolerated_min / 60:.1f} h; "
            f"Redis at {r.redis_used_pct} %"
        )
    report = {
        "date": datetime.now(UTC).isoformat(timespec="seconds"),
        "redis_image": IMAGE,
        "max_memory_mb": args.max_memory_mb,
        "metrics_budget_mb": StreamBudgets().metrics_mb,
        "seconds": seconds,
        "results": [asdict(r) for r in results],
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--max-memory-mb", type=int, default=512)
    parser.add_argument("--output", type=Path, default=Path("docs/benchmarks/bus-latest.json"))
    main(parser.parse_args())
