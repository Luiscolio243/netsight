"""Alert latency benchmark: link failures injected one after another, each followed to
the notices it produces.

Runs against the running compose stack (``make up``, then ``make bench-alerts``), whose
channels are Mailpit and the simulator's stand-in for the Telegram Bot API. For each of
``--faults`` distinct (device, interface) pairs it injects a ``link_down`` in the
simulator, ``--stagger-s`` apart (independent failures, not a burst), and waits for the
alert's first notices. Two numbers per notice, kept apart on purpose:

* **Alert latency** (the success criterion, p95 < 5 s): from the sample that opened the
  anomaly entering the bus to the channel accepting the notice
  (``notified_at - sample_ingested_at``, both recorded by the pipeline).
* **Time to page**: from the fault's real start in the simulator to the same moment. It
  adds the SNMP polling interval and the detector's confirmation (two of three polls),
  which the alert latency excludes by definition; it is reported, not judged.

Pairs with an alert in the last ``--skip-recent-min`` minutes are skipped: within the
cooldown a new anomaly reopens the old alert silently, which is the point of the
cooldown but would measure nothing here. Writes ``docs/benchmarks/alerts-latest.json``.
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncpg
import httpx


def percentile(values: list[float], q: float) -> float:
    """Linear interpolation between closest ranks (numpy's default)."""
    ordered = sorted(values)
    if not ordered:
        return float("nan")
    rank = (len(ordered) - 1) * q / 100
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def summary(values: list[float]) -> dict[str, float | int]:
    return {
        "n": len(values),
        "p50_s": round(percentile(values, 50), 3),
        "p95_s": round(percentile(values, 95), 3),
        "max_s": round(max(values), 3) if values else float("nan"),
    }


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
    }


async def pick_pairs(
    simulator: httpx.AsyncClient, db: asyncpg.Connection, count: int, skip_recent_min: float
) -> list[tuple[str, str]]:
    recent = {
        r["dedup_key"]
        for r in await db.fetch(
            """
            SELECT dedup_key FROM alerts
            WHERE status = 'firing' OR resolved_at > now() - make_interval(mins => $1)
            """,
            skip_recent_min,
        )
    }
    devices = (await simulator.get("/devices")).json()
    # Round-robin over devices so consecutive faults land on different equipment.
    columns = [
        [
            (d["name"], i["name"])
            for i in d["interfaces"]
            if i["oper_up"] and f"{d['name']}|{i['name']}|if_oper_up" not in recent
        ]
        for d in devices
    ]
    pairs: list[tuple[str, str]] = []
    for row in range(max((len(c) for c in columns), default=0)):
        pairs.extend(c[row] for c in columns if row < len(c))
    return pairs[:count]


async def notices_for(
    db: asyncpg.Connection, device: str, interface: str, since: float
) -> list[asyncpg.Record]:
    rows: list[asyncpg.Record] = await db.fetch(
        """
        SELECT n.channel, n.status, n.attempts, n.error,
               extract(epoch FROM n.notified_at - n.sample_ingested_at)::float8 AS latency_s,
               extract(epoch FROM n.notified_at)::float8 AS notified_at,
               extract(epoch FROM an.started_at)::float8 AS anomaly_started_at,
               extract(epoch FROM an.detected_at)::float8 AS anomaly_detected_at
        FROM alerts a
        JOIN notifications n ON n.alert_id = a.id AND n.kind = 'fired'
        LEFT JOIN anomalies an ON an.id = n.anomaly_id
        WHERE a.dedup_key = $1 AND a.fired_at >= to_timestamp($2)
        ORDER BY n.channel
        """,
        f"{device}|{interface}|if_oper_up",
        since,
    )
    return rows


async def main(args: argparse.Namespace) -> int:
    db = await asyncpg.connect(args.database_url, timeout=10)
    async with httpx.AsyncClient(base_url=args.simulator_url, timeout=10) as simulator:
        pairs = await pick_pairs(simulator, db, args.faults, args.skip_recent_min)
        if len(pairs) < args.faults:
            print(f"only {len(pairs)} usable interfaces (others alerted recently)", file=sys.stderr)
        if not pairs:
            return 1
        injected: list[dict[str, Any]] = []
        print(f"injecting {len(pairs)} link failures, {args.stagger_s:.0f} s apart")
        try:
            for n, (device, interface) in enumerate(pairs, 1):
                response = await simulator.post(
                    "/faults",
                    json={"device": device, "kind": "link_down", "interface": interface,
                          "duration_s": args.duration_s},
                )  # fmt: skip
                response.raise_for_status()
                fault = response.json()
                injected.append({"device": device, "interface": interface, "fault": fault})
                print(f"  {n:>2}/{len(pairs)} {device} {interface}", flush=True)
                if n < len(pairs):
                    await asyncio.sleep(args.stagger_s)
            results = await collect(db, injected, args.timeout_s)
        finally:
            for item in injected:
                await simulator.delete(f"/faults/{item['fault']['id']}")
    await db.close()
    report = build_report(results, args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    print_report(report)
    print(f"written to {args.output}")
    return 0 if report["missing"] == 0 else 1


async def collect(
    db: asyncpg.Connection, injected: list[dict[str, Any]], timeout_s: float
) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout_s
    pending = list(injected)
    done: list[dict[str, Any]] = []
    while pending and time.monotonic() < deadline:
        still = []
        for item in pending:
            rows = await notices_for(db, item["device"], item["interface"], item["fault"]["start"])
            if rows and all(r["status"] in {"sent", "failed"} for r in rows):
                done.append({**item, "notices": [dict(r) for r in rows]})
            else:
                still.append(item)
        pending = still
        if pending:
            await asyncio.sleep(1.0)
    done.extend({**item, "notices": []} for item in pending)
    return done


def build_report(results: list[dict[str, Any]], args: argparse.Namespace) -> dict[str, Any]:
    latency: dict[str, list[float]] = {}
    to_page: dict[str, list[float]] = {}
    detection: list[float] = []
    failed = 0
    for item in results:
        start = float(item["fault"]["start"])
        for n in item["notices"]:
            if n["status"] != "sent":
                failed += 1
                continue
            latency.setdefault(n["channel"], []).append(float(n["latency_s"]))
            to_page.setdefault(n["channel"], []).append(float(n["notified_at"]) - start)
        if item["notices"] and item["notices"][0]["anomaly_detected_at"] is not None:
            detection.append(float(item["notices"][0]["anomaly_detected_at"]) - start)
    every = [v for values in latency.values() for v in values]
    return {
        "environment": environment(),
        "parameters": {
            "faults": args.faults,
            "stagger_s": args.stagger_s,
            "duration_s": args.duration_s,
            "channels": "Mailpit (SMTP) and the simulator's Telegram stand-in, same host",
        },
        "faults_measured": sum(1 for r in results if r["notices"]),
        "missing": sum(1 for r in results if not r["notices"]),
        "failed_notices": failed,
        "alert_latency": {
            "definition": "sample that opened the anomaly enters the bus -> channel accepts",
            "all": summary(every),
            **{c: summary(v) for c, v in sorted(latency.items())},
        },
        "detection_s": {
            "definition": "fault start in the simulator -> detector stores the anomaly",
            **summary(detection),
        },
        "time_to_page": {
            "definition": "fault start in the simulator -> channel accepts (reported only)",
            **{c: summary(v) for c, v in sorted(to_page.items())},
        },
        "budget_p95_s": 5.0,
        "meets_budget": bool(every) and percentile(every, 95) < 5.0,
        "faults": [
            {"device": r["device"], "interface": r["interface"], "notices": r["notices"]}
            for r in results
        ],
    }


def print_report(report: dict[str, Any]) -> None:
    print(f"\nfaults measured: {report['faults_measured']}, missing: {report['missing']}, "
          f"failed notices: {report['failed_notices']}")  # fmt: skip
    print("alert latency (bus entry -> channel accepts):")
    for channel, s in report["alert_latency"].items():
        if channel == "definition":
            continue
        print(f"  {channel:<9} n={s['n']:<3} p50 {s['p50_s']:.2f} s  p95 {s['p95_s']:.2f} s  "
              f"max {s['max_s']:.2f} s")  # fmt: skip
    d = report["detection_s"]
    print(f"detection (fault start -> anomaly stored): p50 {d['p50_s']:.1f} s, "
          f"p95 {d['p95_s']:.1f} s")  # fmt: skip
    for channel, s in report["time_to_page"].items():
        if channel != "definition":
            print(f"time to page via {channel}: p50 {s['p50_s']:.1f} s, p95 {s['p95_s']:.1f} s")
    print(f"p95 < 5 s: {'yes' if report['meets_budget'] else 'NO'}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument(
        "--database-url",
        default=os.environ.get(
            "NETSIGHT_IT_DATABASE_URL", "postgresql://netsight:netsight@127.0.0.1:5434/netsight"
        ),
    )
    parser.add_argument(
        "--simulator-url",
        default=os.environ.get("NETSIGHT_IT_SIMULATOR_URL", "http://127.0.0.1:8091"),
    )
    parser.add_argument("--faults", type=int, default=20)
    parser.add_argument("--stagger-s", type=float, default=20.0)
    parser.add_argument("--duration-s", type=float, default=120.0)
    parser.add_argument("--timeout-s", type=float, default=240.0)
    parser.add_argument("--skip-recent-min", type=float, default=20.0)
    parser.add_argument("--output", type=Path, default=Path("docs/benchmarks/alerts-latest.json"))
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
