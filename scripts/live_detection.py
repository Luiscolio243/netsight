"""Live detection quality: the running detector against the simulator's own fault log.

Runs against the compose stack after it has been up for a while (``make up``, wait, then
``make live-detection``). It reads the anomalies the online detector opened
(``source = 'detector'``) and the faults the simulator scheduled or had injected over the
same period, and scores them with the offline definition (``netsight_ml.evaluation``,
ADR-0003): tolerance 300 s, false alarms grouped per device 300 s apart.

Every fault is used to decide whether an anomaly is a false alarm. Faults that are still
in progress (or ended less than the tolerance before now) are not scored as found or
missed; they are listed apart. False alarms are counted per device-hour of the whole
simulated fleet. The result is written to ``docs/benchmarks/live-detection.json``.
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


async def fetch_faults(url: str, since: float) -> tuple[list[Fault], int]:
    """Faults touching ``[since, now]`` (a day earlier too, to match long faults) and the
    fleet size."""
    async with httpx.AsyncClient(base_url=url, timeout=10) as client:
        response = await client.get("/faults", params={"since": since - 86_400.0})
        response.raise_for_status()
        devices = {d["name"] for d in (await client.get("/devices")).json()}
    faults = [f for f in (Fault.model_validate(x) for x in response.json()) if f.device in devices]
    return faults, len(devices)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hours", type=float, default=1.0, help="Period to score, back from now")
    parser.add_argument(
        "--since", type=float, default=None, help="Start (epoch s); overrides --hours"
    )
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
    since = args.since if args.since is not None else now - args.hours * 3600.0
    scored_end = now - TOLERANCE_S
    faults, fleet = await fetch_faults(args.simulator_url, since)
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
        scored_end=now,
        tolerance_s=TOLERANCE_S,
        gap_s=GAP_S,
    )
    in_window = [f for f in faults if since <= f.start < now]
    finished = [f for f in in_window if f.end <= scored_end]
    ongoing = [f for f in in_window if f.end > scored_end]

    def first_opening(fault: Fault) -> float | None:
        times = [
            d.opened_at
            for d in detections
            if d.device == fault.device
            and fault.start <= d.opened_at <= fault.end + TOLERANCE_S
            and fault.affects(d.metric, d.interface)
        ]
        return min(times) if times else None

    found = {f.id: at for f in finished if (at := first_opening(f)) is not None}
    detected = len(found)
    fp = score.false_positive_events
    precision = detected / (detected + fp) if detected + fp else 0.0
    recall = detected / len(finished) if finished else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    delays = sorted(found[f.id] - f.start for f in finished if f.id in found)
    by_kind: dict[str, list[int]] = {}
    for f in finished:
        cell = by_kind.setdefault(f.kind.value, [0, 0])
        cell[0] += f.id in found
        cell[1] += 1
    device_hours = fleet * (now - since) / 3600.0
    result = {
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "since": datetime.fromtimestamp(since, UTC).isoformat(timespec="seconds"),
        "hours": round((now - since) / 3600.0, 2),
        "devices": fleet,
        "faults": len(finished),
        "injected": sum(f.source == "manual" for f in finished),
        "detected": detected,
        "anomalies_opened": len(detections),
        "false_positive_events": fp,
        "false_positive_events_per_device_hour": round(fp / device_hours, 3),
        "precision": round(precision, 3),
        "recall": round(recall, 3),
        "f1": round(f1, 3),
        "delay_median_s": round(statistics.median(delays), 1) if delays else None,
        "delay_max_s": round(delays[-1], 1) if delays else None,
        "recall_by_kind": dict(sorted(by_kind.items())),
        "in_progress": [
            {
                "kind": f.kind.value,
                "device": f.device,
                "interface": f.interface,
                "started": datetime.fromtimestamp(f.start, UTC).isoformat(timespec="seconds"),
                "detected_after_s": None
                if (at := first_opening(f)) is None
                else round(at - f.start, 1),
            }
            for f in ongoing
        ],
        "tolerance_s": TOLERANCE_S,
        "gap_s": GAP_S,
    }
    print(json.dumps(result, indent=2))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
