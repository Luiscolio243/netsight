"""``netsight-simulator`` command line.

Commands:
  serve         Virtual devices over SNMP / UDP echo / syslog, plus the control API.
  backfill      Publish past history for the simulated fleet straight to the bus.
  load          Publish synthetic batches at a fixed rate (ingestion load test).
  agent-config  Write the agent YAML that polls the simulated fleet.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import math
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import structlog
import yaml

from netsight_collectors.simulator.config import SimSettings
from netsight_collectors.simulator.runtime import Simulator, fault_manager_for, fleet_for
from netsight_collectors.simulator.samples import AgentMeasurement, state_to_samples
from netsight_common.bus import MessageBus, create_bus
from netsight_common.logs import configure_logging
from netsight_common.observability import start_metrics_server
from netsight_common.runtime import install_signal_handlers, sleep_or_stop
from netsight_common.schemas import MetricBatch, Topic, encode
from netsight_common.synth import DeviceModel, make_fleet
from netsight_common.timeutil import from_epoch, utcnow

log = structlog.stdlib.get_logger(__name__)


# --------------------------------------------------------------------------- serve
async def serve(settings: SimSettings) -> None:
    import uvicorn  # noqa: PLC0415 - only needed by this command

    from netsight_collectors.simulator.api import create_app  # noqa: PLC0415

    stop = asyncio.Event()
    install_signal_handlers(stop)
    sim = Simulator(settings)
    await sim.start()
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(sim),
            host=settings.bind_host,
            port=settings.control_port,
            log_config=None,
            access_log=False,
        )
    )
    api = asyncio.create_task(server.serve())
    api.add_done_callback(lambda _: stop.set())  # uvicorn handles SIGTERM itself
    try:
        await sim.run(stop)
    finally:
        server.should_exit = True
        await api
        sim.close()


# --------------------------------------------------------------------------- backfill
async def backfill(
    settings: SimSettings,
    bus: MessageBus,
    *,
    days: float,
    step_s: float,
    end: float | None = None,
    chunk: int = 500,
) -> int:
    """Publish one batch per device every ``step_s`` over the last ``days``.

    Faults come from the same day-based schedule as the live simulator, so the ground
    truth is consistent across backfill, restarts and live data. Values carry the agent's
    measurement noise (``AgentMeasurement``), like live data.
    """
    fleet = fleet_for(settings)
    models = [DeviceModel(spec, seed=settings.seed) for spec in fleet]
    measurements = [AgentMeasurement(spec, seed=settings.seed) for spec in fleet]
    faults = fault_manager_for(settings, fleet)
    end = end if end is not None else time.time()
    start = math.floor((end - days * 86_400.0) / step_s) * step_s
    faults.ensure_schedule(start, end)
    window = faults.between(start, end)
    pending: list[bytes] = []
    published = 0
    started = time.perf_counter()
    t = start
    while t < end:
        active = [f for f in window if f.active(t)]
        ts = from_epoch(t)
        for model, measurement in zip(models, measurements, strict=True):
            state = model.state_at(t, active)
            batch = MetricBatch(
                device=model.spec.name,
                ts=ts,
                source="sim",
                agent="simulator-backfill",
                samples=tuple(measurement.samples(t, state)),
            )
            pending.append(encode(batch))
        if len(pending) >= chunk:
            await bus.publish_many(Topic.METRICS, pending)
            published += len(pending)
            pending = []
        t += step_s
    if pending:
        await bus.publish_many(Topic.METRICS, pending)
        published += len(pending)
    log.info(
        "backfill_done",
        messages=published,
        faults=len(window),
        start=from_epoch(start).isoformat(),
        end=from_epoch(end).isoformat(),
        seconds=round(time.perf_counter() - started, 2),
    )
    return published


def _write_marker(marker: Path, published: int) -> None:
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(f"{time.time():.0f} {published}\n", encoding="utf-8")


async def backfill_once(
    settings: SimSettings, bus: MessageBus, *, days: float, step_s: float, marker: Path | None
) -> int:
    """Backfill unless ``marker`` exists, so restarts do not overlap history with live data."""
    if marker is not None and await asyncio.to_thread(marker.exists):
        log.info("backfill_skipped", marker=str(marker))
        return 0
    published = await backfill(settings, bus, days=days, step_s=step_s)
    if marker is not None:
        await asyncio.to_thread(_write_marker, marker, published)
    return published


# --------------------------------------------------------------------------- load
async def load(
    bus: MessageBus,
    *,
    devices: int,
    interfaces: int,
    interval_s: float,
    duration_s: float,
    seed: int,
    stop: asyncio.Event | None = None,
    name_prefix: str = "load",
) -> dict[str, float]:
    """Publish one batch per device every ``interval_s`` for ``duration_s`` seconds."""
    fleet = [
        dataclasses.replace(spec, name=f"{name_prefix}-{spec.name}")
        for spec in make_fleet(devices, seed=seed, interfaces_per_device=interfaces)
    ]
    models = [DeviceModel(spec, seed=seed) for spec in fleet]
    stop = stop or asyncio.Event()
    loop = asyncio.get_running_loop()
    began = loop.time()
    next_round = began
    messages = samples = 0
    late_rounds = 0
    while loop.time() - began < duration_s and not stop.is_set():
        now = time.time()
        ts = utcnow()
        payloads = []
        for model in models:
            batch_samples = state_to_samples(model.spec, model.state_at(now))
            samples += len(batch_samples)
            payloads.append(
                encode(
                    MetricBatch(
                        device=model.spec.name,
                        ts=ts,
                        source="sim",
                        agent="simulator-load",
                        samples=tuple(batch_samples),
                    )
                )
            )
        for i in range(0, len(payloads), 500):
            await bus.publish_many(Topic.METRICS, payloads[i : i + 500])
        messages += len(payloads)
        next_round += interval_s
        delay = next_round - loop.time()
        if delay < 0:
            late_rounds += 1
            next_round = loop.time()
        if await sleep_or_stop(stop, delay):
            break
    elapsed = loop.time() - began
    return {
        "messages": messages,
        "samples": samples,
        "elapsed_s": elapsed,
        "samples_per_min": samples / elapsed * 60.0 if elapsed else 0.0,
        "late_rounds": late_rounds,
    }


# --------------------------------------------------------------------------- agent-config
def agent_config(settings: SimSettings, *, host: str, agent_id: str) -> dict[str, Any]:
    """Agent YAML for the simulated fleet: routers over SNMPv3, switches over SNMPv2c."""
    devices = []
    for index, spec in enumerate(fleet_for(settings)):
        snmp: dict[str, Any] = {"port": settings.snmp_port(index)}
        if spec.kind == "router":
            snmp |= {
                "version": "3",
                "user": settings.v3_user,
                "auth_protocol": "sha",
                "auth_key_env": "SNMP_V3_AUTH_KEY",
                "priv_protocol": "aes",
                "priv_key_env": "SNMP_V3_PRIV_KEY",
            }
        devices.append(
            {
                "name": spec.name,
                "address": host,
                "snmp": snmp,
                "probe": {"port": settings.echo_port(index)},
            }
        )
    return {
        "agent_id": agent_id,
        "defaults": {
            "snmp": {"version": "2c", "community_env": "SNMP_COMMUNITY", "timeout_s": 2.0},
            "probe": {"method": "udp_echo", "count": 5, "interval_s": 0.1, "timeout_s": 1.0},
            "intervals": {"snmp_s": 15, "probe_s": 10, "inventory_s": 600},
        },
        "devices": devices,
        "syslog": {"enabled": True, "port": 5514},
    }


# --------------------------------------------------------------------------- main
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="netsight-simulator", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the virtual devices and the control API")

    bf = sub.add_parser("backfill", help="publish past history to the bus")
    bf.add_argument("--days", type=float, default=2.0)
    bf.add_argument("--step-s", type=float, default=60.0)
    bf.add_argument(
        "--marker",
        type=Path,
        default=None,
        help="skip if this file exists; create it after a successful backfill",
    )

    ld = sub.add_parser("load", help="publish synthetic batches at a fixed rate")
    ld.add_argument("--devices", type=int, default=100)
    ld.add_argument("--interfaces", type=int, default=4)
    ld.add_argument("--interval-s", type=float, default=10.0)
    ld.add_argument("--duration-s", type=float, default=60.0)

    ac = sub.add_parser("agent-config", help="write the agent YAML for the simulated fleet")
    ac.add_argument("--output", type=Path, default=None, help="file to write (default: stdout)")
    ac.add_argument(
        "--host", default="simulator", help="address of the simulator seen by the agent"
    )
    ac.add_argument("--agent-id", default="edge-sim-01")
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    settings = SimSettings()
    command = args.command or "serve"
    if command == "agent-config":
        text = "# Generated by `netsight-simulator agent-config`; regenerate instead of editing.\n"
        text += yaml.safe_dump(
            agent_config(settings, host=args.host, agent_id=args.agent_id), sort_keys=False
        )
        if args.output is None:
            sys.stdout.write(text)
        else:
            args.output.write_text(text, encoding="utf-8", newline="\n")
        return

    configure_logging("simulator", settings.log_level, json=settings.log_json)
    if command == "serve":
        start_metrics_server(settings.metrics_port, component="simulator")
        asyncio.run(serve(settings))
        return

    async def with_bus() -> None:
        bus = create_bus(settings.bus_url)
        try:
            if command == "backfill":
                await backfill_once(
                    settings, bus, days=args.days, step_s=args.step_s, marker=args.marker
                )
            else:
                result = await load(
                    bus,
                    devices=args.devices,
                    interfaces=args.interfaces,
                    interval_s=args.interval_s,
                    duration_s=args.duration_s,
                    seed=settings.seed,
                )
                log.info("load_done", **result)
        finally:
            await bus.close()

    asyncio.run(with_bus())


if __name__ == "__main__":
    main()
