"""The live simulator: advances every virtual device once per tick."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import structlog
from prometheus_client import Counter, Gauge

from netsight_collectors.simulator.config import SimSettings
from netsight_collectors.simulator.faults import FaultManager
from netsight_collectors.simulator.network import SyslogSender, UdpEchoResponder
from netsight_collectors.simulator.snmp_agent import (
    DeviceCounters,
    InterfaceCounters,
    SnmpCredentials,
    VirtualSnmpAgent,
    build_mib,
)
from netsight_common.runtime import sleep_or_stop
from netsight_common.synth import DeviceModel, DeviceSpec, DeviceState, FaultParams, make_fleet
from netsight_common.synth.noise import hash64, stable_id, uniform
from netsight_common.timeutil import from_epoch

log = structlog.stdlib.get_logger(__name__)

ACTIVE_FAULTS = Gauge("netsight_sim_active_faults", "Faults currently active")
TICKS = Counter("netsight_sim_ticks_total", "Simulation ticks")

CPU_HOG_PCT = 85.0
CPU_HOG_EVERY_S = 60.0


@dataclass(slots=True)
class SimDevice:
    index: int
    spec: DeviceSpec
    model: DeviceModel
    boot_time: float
    counters: DeviceCounters = field(default_factory=DeviceCounters)
    snmp: VirtualSnmpAgent | None = None
    echo: asyncio.DatagramTransport | None = None
    state: DeviceState | None = None
    last_t: float | None = None
    oper: dict[str, bool] = field(default_factory=dict)
    last_cpu_hog: float = 0.0

    def quality(self) -> tuple[float, float, float]:
        if self.state is None:
            return 0.0, 1.0, 0.0
        return self.state.loss_pct, self.state.rtt_ms, self.state.jitter_ms


def fleet_for(settings: SimSettings) -> list[DeviceSpec]:
    return make_fleet(
        settings.devices, seed=settings.seed, interfaces_per_device=settings.interfaces_per_device
    )


def fault_manager_for(
    settings: SimSettings, fleet: list[DeviceSpec], *, clock: Callable[[], float] = time.time
) -> FaultManager:
    return FaultManager(
        fleet,
        seed=settings.seed,
        params=FaultParams(per_device_per_day=settings.faults_per_device_per_day),
        log_path=settings.fault_log,
        clock=clock,
    )


class Simulator:
    def __init__(self, settings: SimSettings, *, clock: Callable[[], float] = time.time) -> None:
        self.settings = settings
        self._clock = clock
        fleet = fleet_for(settings)
        self.faults = fault_manager_for(settings, fleet, clock=clock)
        now = clock()
        self.devices: list[SimDevice] = []
        for index, spec in enumerate(fleet):
            device = SimDevice(
                index=index,
                spec=spec,
                model=DeviceModel(spec, seed=settings.seed),
                boot_time=now - 86_400 * (1 + 89 * uniform(settings.seed, stable_id(spec.name))),
            )
            for iface in spec.interfaces:  # counters start at arbitrary, realistic values
                key = stable_id(f"{spec.name}/{iface.name}")
                device.counters.interfaces[iface.name] = InterfaceCounters(
                    in_octets=float(hash64(settings.seed, key, 1) % (1 << 40)),
                    out_octets=float(hash64(settings.seed, key, 2) % (1 << 40)),
                    in_errors=float(hash64(settings.seed, key, 3) % (1 << 20)),
                    out_errors=float(hash64(settings.seed, key, 4) % (1 << 20)),
                    in_discards=float(hash64(settings.seed, key, 5) % (1 << 20)),
                    out_discards=float(hash64(settings.seed, key, 6) % (1 << 20)),
                )
            self.devices.append(device)
        self._by_name = {d.spec.name: d for d in self.devices}
        self._syslog: SyslogSender | None = None

    def device(self, name: str) -> SimDevice | None:
        return self._by_name.get(name)

    async def start(self) -> None:
        s = self.settings
        credentials = SnmpCredentials(
            community=s.community.get_secret_value(),
            v3_user=s.v3_user,
            v3_auth_key=s.v3_auth_key.get_secret_value(),
            v3_priv_key=s.v3_priv_key.get_secret_value(),
        )
        if not credentials.community and not (credentials.v3_auth_key and credentials.v3_priv_key):
            log.warning("snmp_without_credentials", hint="set SNMP_COMMUNITY and/or SNMP_V3_*")
        loop = asyncio.get_running_loop()
        self.tick()
        for device in self.devices:
            device.snmp = VirtualSnmpAgent(
                device.spec.name,
                host=s.bind_host,
                port=s.snmp_port(device.index),
                credentials=credentials,
            )
            await device.snmp.start()
            self._refresh_mib(device, self._clock())
            transport, _ = await loop.create_datagram_endpoint(
                lambda d=device: UdpEchoResponder(d.quality, seed=s.seed + d.index),  # type: ignore[misc]
                local_addr=(s.bind_host, s.echo_port(device.index)),
            )
            device.echo = transport
        if s.syslog_target:
            host, _, port = s.syslog_target.rpartition(":")
            self._syslog = SyslogSender(host, int(port))
            await self._syslog.start()
        log.info(
            "simulator_started",
            devices=len(self.devices),
            snmp_ports=f"{s.snmp_port(0)}-{s.snmp_port(len(self.devices) - 1)}",
            echo_ports=f"{s.echo_port(0)}-{s.echo_port(len(self.devices) - 1)}",
            syslog_target=s.syslog_target or None,
        )

    def tick(self, now: float | None = None) -> None:
        now = self._clock() if now is None else now
        self.faults.ensure_schedule(now - 3600.0, now + 3600.0)
        active = self.faults.active(now)
        for device in self.devices:
            state = device.model.state_at(now, active)
            if device.last_t is not None and now > device.last_t:
                device.counters.advance(state, now - device.last_t)
            device.last_t = now
            device.state = state
            self._emit_syslog(device, state, now)
            self._refresh_mib(device, now)
        ACTIVE_FAULTS.set(len(active))
        TICKS.inc()

    async def run(self, stop: asyncio.Event) -> None:
        async with asyncio.TaskGroup() as tasks:
            if self._syslog is not None:
                tasks.create_task(self._syslog.run(stop))
            while not stop.is_set():
                self.tick()
                await sleep_or_stop(stop, self.settings.tick_s)

    def close(self) -> None:
        for device in self.devices:
            if device.snmp is not None:
                device.snmp.stop()
            if device.echo is not None:
                device.echo.close()
        if self._syslog is not None:
            self._syslog.close()

    def _refresh_mib(self, device: SimDevice, now: float) -> None:
        if device.snmp is None or device.state is None:
            return
        uptime_ticks = int((now - device.boot_time) * 100)
        device.snmp.mib.update(build_mib(device.spec, device.state, device.counters, uptime_ticks))

    def _emit_syslog(self, device: SimDevice, state: DeviceState, now: float) -> None:
        sender = self._syslog
        rfc5424 = device.spec.kind == "router"
        ts = from_epoch(now)
        for iface_spec in device.spec.interfaces:
            up = state.interfaces[iface_spec.name].oper_up
            previous = device.oper.get(iface_spec.name)
            device.oper[iface_spec.name] = up
            if previous is None or previous == up or sender is None:
                continue
            word = "up" if up else "down"
            sender.send(
                hostname=device.spec.name,
                severity=3,
                mnemonic="LINK-3-UPDOWN",
                text=f"Interface {iface_spec.description}, changed state to {word}",
                rfc5424=rfc5424,
                now=ts,
            )
            sender.send(
                hostname=device.spec.name,
                severity=5,
                mnemonic="LINEPROTO-5-UPDOWN",
                text=(
                    f"Line protocol on Interface {iface_spec.description}, changed state to {word}"
                ),
                rfc5424=rfc5424,
                now=ts,
            )
        if (
            sender is not None
            and state.cpu_pct > CPU_HOG_PCT
            and now - device.last_cpu_hog >= CPU_HOG_EVERY_S
        ):
            device.last_cpu_hog = now
            sender.send(
                hostname=device.spec.name,
                severity=3,
                mnemonic="SYS-3-CPUHOG",
                text=f"Task is running for ({int(state.cpu_pct * 20)})msecs, more than (2000)msecs",
                rfc5424=rfc5424,
                now=ts,
            )
