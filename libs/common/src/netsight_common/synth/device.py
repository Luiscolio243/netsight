"""Virtual network devices: baseline behaviour plus the effect of active faults."""

from __future__ import annotations

import math
import random
from collections.abc import Iterable
from dataclasses import dataclass

from netsight_common.synth.faults import INTERFACE_FAULTS, Fault, FaultKind
from netsight_common.synth.noise import gaussian, hash64, stable_id, uniform, value_noise
from netsight_common.synth.traffic import DailyProfile

_ROLES: tuple[tuple[str, str], ...] = (
    ("core-rtr", "router"),
    ("edge-rtr", "router"),
    ("dist-sw", "switch"),
    ("access-sw", "switch"),
)


@dataclass(frozen=True, slots=True)
class InterfaceSpec:
    name: str
    """Short name, as in ``ifName`` (e.g. ``Gi1/0/1``)."""
    index: int
    description: str
    """Long name, as in ``ifDescr``."""
    speed_bps: int
    rx: DailyProfile
    tx: DailyProfile


@dataclass(frozen=True, slots=True)
class DeviceSpec:
    name: str
    kind: str
    interfaces: tuple[InterfaceSpec, ...]
    cpu_base: float
    mem_base: float
    rtt_base_ms: float
    mem_total_kb: int = 4_194_304

    def interface(self, name: str | None) -> InterfaceSpec:
        for spec in self.interfaces:
            if spec.name == name:
                return spec
        return self.interfaces[0]


@dataclass(slots=True)
class InterfaceState:
    in_bps: float
    out_bps: float
    in_errors_ps: float
    out_errors_ps: float
    in_discards_ps: float
    out_discards_ps: float
    oper_up: bool = True


@dataclass(slots=True)
class DeviceState:
    t: float
    interfaces: dict[str, InterfaceState]
    cpu_pct: float
    mem_used_pct: float
    rtt_ms: float
    jitter_ms: float
    loss_pct: float


def make_fleet(count: int, *, seed: int, interfaces_per_device: int = 4) -> list[DeviceSpec]:
    """Deterministic fleet of routers and switches with varied traffic profiles."""
    fleet = []
    for i in range(count):
        role, kind = _ROLES[i % len(_ROLES)]
        rng = random.Random(hash64(seed, i))  # noqa: S311 - simulation, not cryptography
        if kind == "router":
            speed, short, long_ = 10_000_000_000, "Te0/0/{k}", "TenGigabitEthernet0/0/{k}"
        else:
            speed, short, long_ = 1_000_000_000, "Gi1/0/{k}", "GigabitEthernet1/0/{k}"
        peak = rng.uniform(12.0, 18.0)
        interfaces = []
        for k in range(interfaces_per_device):
            rx_base = speed * rng.uniform(0.05, 0.35)
            amplitude = rng.uniform(0.3, 0.7)
            interfaces.append(
                InterfaceSpec(
                    name=short.format(k=k + 1),
                    index=k + 1,
                    description=long_.format(k=k + 1),
                    speed_bps=speed,
                    rx=DailyProfile(
                        base=rx_base,
                        amplitude=amplitude,
                        peak_hour=peak + rng.uniform(-1.0, 1.0),
                        noise=rng.uniform(0.05, 0.12),
                    ),
                    tx=DailyProfile(
                        base=rx_base * rng.uniform(0.6, 1.3),
                        amplitude=amplitude * rng.uniform(0.8, 1.1),
                        peak_hour=peak + rng.uniform(-1.0, 1.0),
                        noise=rng.uniform(0.05, 0.12),
                    ),
                )
            )
        fleet.append(
            DeviceSpec(
                name=f"{role}-{i + 1:02d}",
                kind=kind,
                interfaces=tuple(interfaces),
                cpu_base=rng.uniform(10.0, 35.0),
                mem_base=rng.uniform(35.0, 60.0),
                rtt_base_ms=rng.uniform(1.0, 25.0),
            )
        )
    return fleet


class DeviceModel:
    """Computes the state of one virtual device at any epoch second."""

    def __init__(self, spec: DeviceSpec, seed: int) -> None:
        self.spec = spec
        self._seed = seed
        self._key = stable_id(spec.name)
        self._if_keys = {i.name: stable_id(f"{spec.name}/{i.name}") for i in spec.interfaces}

    def baseline(self, t: float) -> DeviceState:
        seed, key = self._seed, self._key
        interfaces: dict[str, InterfaceState] = {}
        utils = []
        for spec in self.spec.interfaces:
            if_key = self._if_keys[spec.name]
            rx = min(spec.rx.value(t, seed, if_key * 2), spec.speed_bps * 0.97)
            tx = min(spec.tx.value(t, seed, if_key * 2 + 1), spec.speed_bps * 0.97)
            util = max(rx, tx) / spec.speed_bps
            utils.append(util)
            step = math.floor(t / 30.0)
            interfaces[spec.name] = InterfaceState(
                in_bps=rx,
                out_bps=tx,
                in_errors_ps=max(0.0, 0.03 * gaussian(seed, if_key, step, 7)),
                out_errors_ps=max(0.0, 0.02 * gaussian(seed, if_key, step, 8)),
                in_discards_ps=50.0 * (rx / spec.speed_bps) ** 6,
                out_discards_ps=50.0 * (tx / spec.speed_bps) ** 6,
            )
        load = self.spec.interfaces[0].rx.shape(t) / (1.0 + self.spec.interfaces[0].rx.amplitude)
        cpu = self.spec.cpu_base * (0.7 + 0.6 * load) + 2.5 * value_noise(seed, key, t, 120.0)
        mem = self.spec.mem_base + 1.5 * value_noise(seed, key + 1, t, 3600.0)
        rtt = self.spec.rtt_base_ms * (1.0 + 0.1 * value_noise(seed, key + 2, t, 60.0))
        rtt += 0.3 * abs(gaussian(seed, key + 3, math.floor(t / 10.0)))
        jitter = 0.06 * rtt + 0.2 * abs(gaussian(seed, key + 4, math.floor(t / 10.0)))
        loss = 0.1 if uniform(seed, key + 5, math.floor(t / 60.0)) < 0.05 else 0.0
        return DeviceState(
            t=t,
            interfaces=interfaces,
            cpu_pct=cpu,
            mem_used_pct=mem,
            rtt_ms=rtt,
            jitter_ms=jitter,
            loss_pct=loss,
        )

    def state_at(self, t: float, faults: Iterable[Fault] = ()) -> DeviceState:
        state = self.baseline(t)
        for fault in faults:
            if fault.device == self.spec.name and fault.active(t):
                self._apply(fault, state, t)
        state.cpu_pct = min(99.5, max(0.5, state.cpu_pct))
        state.mem_used_pct = min(99.5, max(1.0, state.mem_used_pct))
        state.loss_pct = min(100.0, max(0.0, state.loss_pct))
        state.rtt_ms = max(0.05, state.rtt_ms)
        state.jitter_ms = max(0.0, state.jitter_ms)
        return state

    def _apply(self, fault: Fault, state: DeviceState, t: float) -> None:
        mag = fault.magnitude
        noise = gaussian(self._seed, self._key, math.floor(t / 10.0), 99)
        if fault.kind in INTERFACE_FAULTS:
            spec = self.spec.interface(fault.interface)
            iface = state.interfaces[spec.name]
            if fault.kind is FaultKind.LINK_DOWN:
                _link_down(iface)
            elif fault.kind is FaultKind.FLAPPING:
                period = 20.0 + 40.0 * (1.0 - mag)
                phase = ((t - fault.start) % period) / period
                if phase < 0.4:
                    _link_down(iface)
                else:
                    iface.in_bps *= 0.6
                    iface.out_bps *= 0.6
                    iface.in_errors_ps += 2.0 + 8.0 * mag
            else:  # saturation
                target = spec.speed_bps * (0.93 + 0.06 * mag) * (1.0 + 0.005 * noise)
                iface.out_bps = min(spec.speed_bps * 0.995, max(iface.out_bps, target))
                iface.out_discards_ps += 20.0 + 300.0 * mag
                state.rtt_ms += 15.0 + 60.0 * mag * (0.8 + 0.2 * abs(noise))
                state.jitter_ms += 5.0 + 15.0 * mag
                state.loss_pct += 0.5 + 3.0 * mag
        elif fault.kind is FaultKind.PACKET_LOSS:
            state.loss_pct += 5.0 + 25.0 * mag
            state.jitter_ms += 2.0 + 8.0 * mag
            state.rtt_ms += 2.0 + 10.0 * mag
        else:  # degradation: gradual ramp over the fault's duration
            p = fault.progress(t) * mag
            state.cpu_pct += (96.0 - state.cpu_pct) * p
            state.mem_used_pct += (95.0 - state.mem_used_pct) * p * 0.7
            state.rtt_ms *= 1.0 + 2.5 * p
            for iface in state.interfaces.values():
                iface.in_errors_ps += 20.0 * p


def _link_down(iface: InterfaceState) -> None:
    iface.oper_up = False
    iface.in_bps = iface.out_bps = 0.0
    iface.in_errors_ps = iface.out_errors_ps = 0.0
    iface.in_discards_ps = iface.out_discards_ps = 0.0
