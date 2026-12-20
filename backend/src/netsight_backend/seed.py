"""``netsight-seed-demo``: load the simulator's faults as ``ground_truth`` anomalies.

Until the detector exists (Phase 3) the anomaly timeline would be empty. This command
copies the simulator's ground-truth faults into ``anomalies`` with
``source = 'ground_truth'``, so the dashboard can be developed and demonstrated. It is
idempotent (keyed on the fault id) and runs only when asked for (``make
seed-demo-anomalies``). Detector output will use the model name as its source, so the
two are never mixed up.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import asyncpg
import structlog
from pydantic import TypeAdapter

from netsight_backend.settings import DatabaseSettings
from netsight_common.logs import configure_logging
from netsight_common.metrics import Metric
from netsight_common.synth import Fault, FaultKind
from netsight_common.synth.faults import AFFECTED_METRICS
from netsight_common.timeutil import from_epoch

log = structlog.stdlib.get_logger(__name__)

SOURCE = "ground_truth"

# Summaries are shown to operators as they are, so they are written in Spanish, the
# language of the dashboard (code and logs stay in English).
_PRIMARY: dict[FaultKind, tuple[Metric, str, str]] = {
    FaultKind.LINK_DOWN: (Metric.IF_OPER_UP, "critical", "Caída de enlace"),
    FaultKind.FLAPPING: (Metric.IF_OPER_UP, "warning", "Enlace intermitente"),
    FaultKind.SATURATION: (Metric.IF_OUT_UTIL_PCT, "warning", "Saturación del enlace"),
    FaultKind.PACKET_LOSS: (Metric.PROBE_LOSS_PCT, "warning", "Pérdida de paquetes"),
    FaultKind.DEGRADATION: (Metric.CPU_PCT, "warning", "Degradación gradual"),
}

_FAULTS = TypeAdapter(list[Fault])


@dataclass(frozen=True, slots=True)
class SeedResult:
    faults: int
    written: int
    skipped_unknown_device: int


def fetch_faults(simulator_url: str, since: float, timeout_s: float = 10.0) -> list[Fault]:
    url = f"{simulator_url.rstrip('/')}/faults?{urllib.parse.urlencode({'since': since})}"
    if not url.startswith(("http://", "https://")):
        msg = "simulator URL must be http(s)"
        raise ValueError(msg)
    with urllib.request.urlopen(url, timeout=timeout_s) as response:  # noqa: S310 - checked above
        return _FAULTS.validate_json(response.read())


def anomaly_row(fault: Fault, now: float) -> dict[str, Any]:
    metric, severity, title = _PRIMARY[fault.kind]
    where = f" en {fault.interface}" if fault.interface else ""
    return {
        "metric": str(metric),
        "kind": fault.kind.value,
        "external_id": fault.id,
        "severity": severity,
        "score": fault.magnitude,
        "started_at": from_epoch(fault.start),
        "ended_at": from_epoch(fault.end) if fault.end <= now else None,
        "summary": f"{title}{where} (falla simulada, magnitud {fault.magnitude:.2f})",
        "details": json.dumps(
            {
                "fault_id": fault.id,
                "fault_source": fault.source,
                "magnitude": fault.magnitude,
                "affected_metrics": sorted(str(m) for m in AFFECTED_METRICS[fault.kind]),
            }
        ),
    }


_UPSERT = """
INSERT INTO anomalies (device_id, interface_id, metric, kind, source, external_id, severity,
                       score, started_at, ended_at, detected_at, summary, details)
SELECT d.id, i.id, $3, $4, $5, $6, $7, $8, $9, $10, $9, $11, $12::jsonb
FROM devices d
LEFT JOIN interfaces i ON i.device_id = d.id AND i.name = $2
WHERE d.name = $1
ON CONFLICT (source, external_id) DO UPDATE
SET ended_at = excluded.ended_at, summary = excluded.summary, details = excluded.details
"""


async def seed(dsn: str, faults: Sequence[Fault], *, now: float | None = None) -> SeedResult:
    now = time.time() if now is None else now
    connection = await asyncpg.connect(dsn)
    written = skipped = 0
    try:
        for fault in faults:
            if fault.start > now:  # scheduled for later: not ground truth yet
                continue
            row = anomaly_row(fault, now)
            status = await connection.execute(
                _UPSERT,
                fault.device,
                fault.interface,
                row["metric"],
                row["kind"],
                SOURCE,
                row["external_id"],
                row["severity"],
                row["score"],
                row["started_at"],
                row["ended_at"],
                row["summary"],
                row["details"],
            )
            if status.endswith(" 0"):
                skipped += 1
            else:
                written += 1
    finally:
        await connection.close()
    return SeedResult(faults=len(faults), written=written, skipped_unknown_device=skipped)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="netsight-seed-demo", description=__doc__)
    parser.add_argument("--simulator", default="http://simulator:8090", help="simulator API URL")
    parser.add_argument("--days", type=float, default=3.0, help="how far back to load faults")
    args = parser.parse_args(argv)
    configure_logging("seed")
    settings = DatabaseSettings()
    try:
        faults = fetch_faults(args.simulator, time.time() - args.days * 86_400)
        result = asyncio.run(seed(settings.asyncpg_dsn(), faults))
    except Exception:
        log.exception("seed_failed")
        sys.exit(1)
    log.info(
        "seed_done",
        faults=result.faults,
        written=result.written,
        skipped_unknown_device=result.skipped_unknown_device,
    )


if __name__ == "__main__":
    main()
