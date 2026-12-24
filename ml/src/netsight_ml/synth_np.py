"""Vectorised twin of ``netsight_common.synth`` for offline dataset generation.

The scalar model evaluates one device at one instant (~1.5 ms); a labelled dataset needs
millions of instants. This module computes the same functions over a whole time axis at
once with NumPy and must return the same values as the scalar code: ``test_synth_np``
checks every quantity against ``DeviceModel.state_at`` on random instants, so the
simulator, the history backfill and the datasets keep one generative process.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from netsight_common.synth import DailyProfile, DeviceSpec, Fault, FaultKind
from netsight_common.synth.faults import INTERFACE_FAULTS
from netsight_common.synth.noise import stable_id

Floats = NDArray[np.float64]
Bools = NDArray[np.bool_]

_MASK = (1 << 64) - 1
_GOLDEN = 0x9E3779B97F4A7C15
_START = 0x243F6A8885A308D3
_DAY_S = 86_400.0
_EPOCH_WEEKDAY = 3


def _splitmix64(x: int) -> int:
    x = (x + _GOLDEN) & _MASK
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _MASK
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & _MASK
    return x ^ (x >> 31)


def _splitmix64_np(x: NDArray[np.uint64]) -> NDArray[np.uint64]:
    with np.errstate(over="ignore"):
        x = x + np.uint64(_GOLDEN)
        x = (x ^ (x >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        x = (x ^ (x >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return x ^ (x >> np.uint64(31))


def _prefix(*parts: int) -> int:
    """State of ``hash64`` after mixing the leading scalar parts."""
    h = _START
    for part in parts:
        h = _splitmix64(h ^ (part & _MASK))
    return h


def _hash(prefix: int, index: NDArray[np.int64], suffix: tuple[int, ...]) -> NDArray[np.uint64]:
    # int64 -> uint64 wraps negative values, which equals ``part & _MASK`` in the scalar code.
    h = _splitmix64_np(np.uint64(prefix) ^ index.astype(np.uint64))
    for part in suffix:
        h = _splitmix64_np(h ^ np.uint64(part & _MASK))
    return h


def uniform(prefix: int, index: NDArray[np.int64], *suffix: int) -> Floats:
    """``noise.uniform(seed, key, index, *suffix)`` with ``prefix = _prefix(seed, key)``."""
    return (_hash(prefix, index, suffix) >> np.uint64(11)).astype(np.float64) * (1.0 / (1 << 53))


def gaussian(prefix: int, index: NDArray[np.int64], *suffix: int) -> Floats:
    u1 = np.maximum(uniform(prefix, index, *suffix, 1), 1e-12)
    u2 = uniform(prefix, index, *suffix, 2)
    return np.sqrt(-2.0 * np.log(u1)) * np.cos(2.0 * math.pi * u2)


def _floor(values: Floats) -> NDArray[np.int64]:
    return np.floor(values).astype(np.int64)


def value_noise(seed: int, key: int, t: Floats, period: float) -> Floats:
    x = t / period
    k = _floor(x)
    frac = x - k
    prefix = _prefix(seed, key)
    a = gaussian(prefix, k)
    b = gaussian(prefix, k + 1)
    s = frac * frac * (3.0 - 2.0 * frac)
    return a + (b - a) * s


def profile_shape(profile: DailyProfile, t: Floats) -> Floats:
    hour = (t % _DAY_S) / 3600.0
    daily = 1.0 + profile.amplitude * np.cos(2.0 * math.pi * (hour - profile.peak_hour) / 24.0)
    weekday = (_floor(t / _DAY_S) + _EPOCH_WEEKDAY) % 7
    weekly = np.where(weekday >= 5, profile.weekend_factor, 1.0)
    return daily * weekly


def profile_value(profile: DailyProfile, t: Floats, seed: int, key: int) -> Floats:
    smooth = value_noise(seed, key, t, 300.0)
    fast = gaussian(_prefix(seed, key ^ 0x5BD1E995), _floor(t / 10.0))
    z = 0.8 * smooth + 0.35 * fast
    return np.maximum(0.0, profile.base * profile_shape(profile, t) * (1.0 + profile.noise * z))


@dataclass(slots=True)
class InterfaceArrays:
    in_bps: Floats
    out_bps: Floats
    in_errors_ps: Floats
    out_errors_ps: Floats
    in_discards_ps: Floats
    out_discards_ps: Floats
    oper_up: Bools


@dataclass(slots=True)
class DeviceArrays:
    """State of one device over a time axis (same fields as ``DeviceState``)."""

    t: Floats
    interfaces: dict[str, InterfaceArrays]
    cpu_pct: Floats
    mem_used_pct: Floats
    rtt_ms: Floats
    jitter_ms: Floats
    loss_pct: Floats


class DeviceModelNp:
    """``DeviceModel`` over arrays of instants."""

    def __init__(self, spec: DeviceSpec, seed: int) -> None:
        self.spec = spec
        self._seed = seed
        self._key = stable_id(spec.name)
        self._if_keys = {i.name: stable_id(f"{spec.name}/{i.name}") for i in spec.interfaces}

    def baseline(self, t: Floats) -> DeviceArrays:
        seed, key = self._seed, self._key
        interfaces: dict[str, InterfaceArrays] = {}
        step = _floor(t / 30.0)
        for spec in self.spec.interfaces:
            if_key = self._if_keys[spec.name]
            rx = np.minimum(profile_value(spec.rx, t, seed, if_key * 2), spec.speed_bps * 0.97)
            tx = np.minimum(profile_value(spec.tx, t, seed, if_key * 2 + 1), spec.speed_bps * 0.97)
            prefix = _prefix(seed, if_key)
            interfaces[spec.name] = InterfaceArrays(
                in_bps=rx,
                out_bps=tx,
                in_errors_ps=np.maximum(0.0, 0.03 * gaussian(prefix, step, 7)),
                out_errors_ps=np.maximum(0.0, 0.02 * gaussian(prefix, step, 8)),
                in_discards_ps=50.0 * (rx / spec.speed_bps) ** 6,
                out_discards_ps=50.0 * (tx / spec.speed_bps) ** 6,
                oper_up=np.ones(t.shape, dtype=np.bool_),
            )
        first = self.spec.interfaces[0].rx
        load = profile_shape(first, t) / (1.0 + first.amplitude)
        cpu = self.spec.cpu_base * (0.7 + 0.6 * load) + 2.5 * value_noise(seed, key, t, 120.0)
        mem = self.spec.mem_base + 1.5 * value_noise(seed, key + 1, t, 3600.0)
        rtt = self.spec.rtt_base_ms * (1.0 + 0.1 * value_noise(seed, key + 2, t, 60.0))
        tick = _floor(t / 10.0)
        rtt = rtt + 0.3 * np.abs(gaussian(_prefix(seed, key + 3), tick))
        jitter = 0.06 * rtt + 0.2 * np.abs(gaussian(_prefix(seed, key + 4), tick))
        loss = np.where(uniform(_prefix(seed, key + 5), _floor(t / 60.0)) < 0.05, 0.1, 0.0)
        return DeviceArrays(
            t=t,
            interfaces=interfaces,
            cpu_pct=cpu,
            mem_used_pct=mem,
            rtt_ms=rtt,
            jitter_ms=jitter,
            loss_pct=loss,
        )

    def states(self, t: Floats, faults: Iterable[Fault] = ()) -> DeviceArrays:
        state = self.baseline(t)
        for fault in faults:
            if fault.device != self.spec.name:
                continue
            active = (t >= fault.start) & (t < fault.end)
            if active.any():
                self._apply(fault, state, np.flatnonzero(active))
        state.cpu_pct = np.minimum(99.5, np.maximum(0.5, state.cpu_pct))
        state.mem_used_pct = np.minimum(99.5, np.maximum(1.0, state.mem_used_pct))
        state.loss_pct = np.minimum(100.0, np.maximum(0.0, state.loss_pct))
        state.rtt_ms = np.maximum(0.05, state.rtt_ms)
        state.jitter_ms = np.maximum(0.0, state.jitter_ms)
        return state

    def _apply(self, fault: Fault, state: DeviceArrays, at: NDArray[np.intp]) -> None:
        mag = fault.magnitude
        t = state.t[at]
        noise = gaussian(_prefix(self._seed, self._key), _floor(t / 10.0), 99)
        if fault.kind in INTERFACE_FAULTS:
            spec = self.spec.interface(fault.interface)
            iface = state.interfaces[spec.name]
            if fault.kind is FaultKind.LINK_DOWN:
                _link_down(iface, at)
            elif fault.kind is FaultKind.FLAPPING:
                period = 20.0 + 40.0 * (1.0 - mag)
                phase = ((t - fault.start) % period) / period
                down = at[phase < 0.4]
                up = at[phase >= 0.4]
                _link_down(iface, down)
                iface.in_bps[up] *= 0.6
                iface.out_bps[up] *= 0.6
                iface.in_errors_ps[up] += 2.0 + 8.0 * mag
            else:  # saturation
                target = spec.speed_bps * (0.93 + 0.06 * mag) * (1.0 + 0.005 * noise)
                iface.out_bps[at] = np.minimum(
                    spec.speed_bps * 0.995, np.maximum(iface.out_bps[at], target)
                )
                iface.out_discards_ps[at] += 20.0 + 300.0 * mag
                state.rtt_ms[at] += 15.0 + 60.0 * mag * (0.8 + 0.2 * np.abs(noise))
                state.jitter_ms[at] += 5.0 + 15.0 * mag
                state.loss_pct[at] += 0.5 + 3.0 * mag
        elif fault.kind is FaultKind.PACKET_LOSS:
            state.loss_pct[at] += 5.0 + 25.0 * mag
            state.jitter_ms[at] += 2.0 + 8.0 * mag
            state.rtt_ms[at] += 2.0 + 10.0 * mag
        else:  # degradation
            if fault.end <= fault.start:
                progress = np.ones(t.shape)
            else:
                progress = np.minimum(1.0, np.maximum(0.0, (t - fault.start) / fault.duration))
            p = progress * mag
            state.cpu_pct[at] += (96.0 - state.cpu_pct[at]) * p
            state.mem_used_pct[at] += (95.0 - state.mem_used_pct[at]) * p * 0.7
            state.rtt_ms[at] *= 1.0 + 2.5 * p
            for iface in state.interfaces.values():
                iface.in_errors_ps[at] += 20.0 * p


def _link_down(iface: InterfaceArrays, at: NDArray[np.intp]) -> None:
    iface.oper_up[at] = False
    for values in (
        iface.in_bps,
        iface.out_bps,
        iface.in_errors_ps,
        iface.out_errors_ps,
        iface.in_discards_ps,
        iface.out_discards_ps,
    ):
        values[at] = 0.0
