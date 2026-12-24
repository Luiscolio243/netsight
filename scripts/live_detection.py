"""Live detection quality: the running detector against the simulator's own fault log.

Runs against the compose stack after it has been up for a while (``make up``, wait, then
``make live-detection``). It reads the anomalies the online detector opened
(``source = 'detector'``) and the faults the simulator scheduled or had injected over the
same period, and scores them with the offline definition (``netsight_ml.evaluation``,
ADR-0003): tolerance 300 s, false alarms grouped per device 300 s apart.

Faults that ended less than the tolerance before now are left out (they could still be
detected). The result is written to ``docs/benchmarks/live-detection.json``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
import httpx

from netsight_common.synth.faults import Fault
from netsight_ml.evaluation import Detection, Event, score_events

TOLERANCE_S = 300.0
GAP_S = 300.0


async def fetch_detections(url: str, since: float, until: float) -> list[Detection]:
    connection = await asyncpg.connect(url, timeout=10)
    try:
        rows = await connection.fetch(
            """
            SELECT d.name AS device, i.name AS interface, a.metric,
                   extract(epoch FROM a.started_at) AS opened_at,
                   extract(epoch FROM a.ended_at) AS closed_at, a.score
            FROM anomalies a
            JOIN devices d ON d.id = a.device_id
            LEFT JOIN interfaces i ON i.id = a.interface_id
            WHERE a.source = 'detector'
              AND a.started_at >= to_timestamp($1) AND a.started_at < to_timestamp($2)
            """,
            since,
            until,
        )
    finally:
        await connection.close()
    return [
        Detection(
            device=r["device"],
            interface=r["interface"],
            metric=r["metric"] or "",
            opened_at=float(r["opened_at"]),
            closed_at=None if r["closed_at"] is None else float(r["closed_at"]),
            peak=float(r["score"] or 0.0),
        )
        for r in rows
    ]


async def fetch_faults(url: str, since: float) -> list[Fault]:
    async with httpx.AsyncClient(base_url=url, timeout=10) as client:
        response = await client.get("/faults", params={"since": since})
        response.raise_for_status()
        devices = {d["name"] for d in (await client.get("/devices")).json()}
    return [f for f in (Fault.model_validate(x) for x in response.json()) if f.device in devices]


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hours", type=float, default=1.0, help="Period to score, back from now")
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
    parser.add_argument("--out", type=Path, default=Path("docs/benchmarks/live-detection.json"))
    args = parser.parse_args(argv)

    now = time.time()
    since = now - args.hours * 3600.0
    scored_end = now - TOLERANCE_S
    faults = [f for f in await fetch_faults(args.simulator_url, since) if f.end <= scored_end]
    detections = await fetch_detections(args.database_url, since, now)
    events = [
        Event(id=f.id, device=f.device, kind=f.kind.value, start=f.start, end=f.end,
              affects=f.affects)
        for f in faults
    ]  # fmt: skip
    score = score_events(
        detections,
        events,
        scored_start=since,
        scored_end=scored_end,
        tolerance_s=TOLERANCE_S,
        gap_s=GAP_S,
    )
    devices = len({f.device for f in faults} | {d.device for d in detections})
    device_hours = max(devices, 1) * (scored_end - since) / 3600.0
    delays = sorted(score.delays_s)
    result = {
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "hours": round((scored_end - since) / 3600.0, 2),
        "devices": devices,
        "faults": score.events,
        "injected": sum(f.source == "manual" for f in faults),
        "detected": score.detected,
        "anomalies_opened": len(detections),
        "false_positive_events": score.false_positive_events,
        "false_positive_events_per_device_hour": round(
            score.false_positive_events / device_hours, 3
        ),
        "precision": round(score.precision, 3),
        "recall": round(score.recall, 3),
        "f1": round(score.f1, 3),
        "delay_median_s": round(statistics.median(delays), 1) if delays else None,
        "delay_max_s": round(delays[-1], 1) if delays else None,
        "recall_by_kind": {k: list(v) for k, v in sorted(score.recall_by_kind.items())},
        "tolerance_s": TOLERANCE_S,
        "gap_s": GAP_S,
    }
    print(json.dumps(result, indent=2))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
