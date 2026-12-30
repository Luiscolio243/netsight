"""HTTP control API of the simulator: inspect devices, inject and end faults."""

from __future__ import annotations

from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, status
from pydantic import BaseModel, Field

from netsight_collectors.simulator.faults import UnknownDeviceError
from netsight_collectors.simulator.runtime import Simulator
from netsight_collectors.simulator.telegram import FakeTelegram, create_router
from netsight_common.synth import Fault, FaultKind

MAX_HISTORY_S = 31 * 86_400.0


class InterfaceView(BaseModel):
    name: str
    description: str
    speed_bps: int
    oper_up: bool | None
    in_bps: float | None
    out_bps: float | None


class DeviceView(BaseModel):
    name: str
    kind: str
    snmp_port: int
    echo_port: int
    cpu_pct: float | None
    mem_used_pct: float | None
    rtt_ms: float | None
    loss_pct: float | None
    interfaces: list[InterfaceView]


class FaultRequest(BaseModel):
    device: str
    kind: FaultKind
    interface: str | None = None
    duration_s: float = Field(default=300.0, ge=5.0, le=86_400.0)
    magnitude: float = Field(default=1.0, ge=0.0, le=1.0)


def create_app(sim: Simulator) -> FastAPI:
    """Routes are ``async`` on purpose: they run on the simulator's event loop thread."""
    app = FastAPI(
        title="NetSight device simulator",
        version="0.1.0",
        description="Virtual network devices with injectable faults (development only).",
    )
    app.include_router(create_router(FakeTelegram()))

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/devices")
    async def devices() -> list[DeviceView]:
        out = []
        for d in sim.devices:
            state = d.state
            out.append(
                DeviceView(
                    name=d.spec.name,
                    kind=d.spec.kind,
                    snmp_port=sim.settings.snmp_port(d.index),
                    echo_port=sim.settings.echo_port(d.index),
                    cpu_pct=state.cpu_pct if state else None,
                    mem_used_pct=state.mem_used_pct if state else None,
                    rtt_ms=state.rtt_ms if state else None,
                    loss_pct=state.loss_pct if state else None,
                    interfaces=[
                        InterfaceView(
                            name=i.name,
                            description=i.description,
                            speed_bps=i.speed_bps,
                            oper_up=state.interfaces[i.name].oper_up if state else None,
                            in_bps=state.interfaces[i.name].in_bps if state else None,
                            out_bps=state.interfaces[i.name].out_bps if state else None,
                        )
                        for i in d.spec.interfaces
                    ],
                )
            )
        return out

    @app.get("/faults")
    async def faults(
        active: Annotated[bool, Query(description="Only faults active now")] = False,
        since: Annotated[
            float | None, Query(description="Epoch seconds; at most 31 days back")
        ] = None,
    ) -> list[Fault]:
        now = sim.faults.now()
        if active:
            return sim.faults.active(now)
        start = max(since if since is not None else now - 86_400.0, now - MAX_HISTORY_S)
        sim.faults.ensure_schedule(start, now)  # the schedule is deterministic per day
        return sim.faults.between(start, now + 86_400.0)

    @app.post("/faults", status_code=status.HTTP_201_CREATED)
    async def inject(request: FaultRequest) -> Fault:
        try:
            fault = sim.faults.inject(
                device=request.device,
                kind=request.kind,
                duration_s=request.duration_s,
                interface=request.interface,
                magnitude=request.magnitude,
            )
        except UnknownDeviceError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown device {exc}") from exc
        sim.tick()  # apply immediately instead of waiting for the next tick
        return fault

    @app.delete("/faults/{fault_id}")
    async def end(fault_id: str) -> Fault:
        fault = sim.faults.end(fault_id)
        if fault is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown fault")
        sim.tick()
        return fault

    return app
