"""Random fault schedules from a seed and explicit parameter ranges.

Train and test datasets (Phase 3) use different seeds *and* different parameters
(durations, magnitudes, hours of day), so a model is never evaluated on the exact
pattern it was fitted on.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from netsight_common.synth.device import DeviceSpec
from netsight_common.synth.faults import INTERFACE_FAULTS, Fault, FaultKind
from netsight_common.synth.noise import hash64, stable_id

_DEFAULT_DURATIONS: dict[FaultKind, tuple[float, float]] = {
    FaultKind.LINK_DOWN: (120.0, 900.0),
    FaultKind.FLAPPING: (180.0, 900.0),
    FaultKind.SATURATION: (300.0, 1800.0),
    FaultKind.PACKET_LOSS: (180.0, 900.0),
    FaultKind.DEGRADATION: (1800.0, 7200.0),
}


@dataclass(frozen=True, slots=True)
class FaultParams:
    per_device_per_day: float = 2.0
    weights: Mapping[FaultKind, float] = field(
        default_factory=lambda: dict.fromkeys(FaultKind, 1.0)
    )
    durations_s: Mapping[FaultKind, tuple[float, float]] = field(
        default_factory=lambda: dict(_DEFAULT_DURATIONS)
    )
    magnitude: tuple[float, float] = (0.5, 1.0)
    start_hours: tuple[float, float] = (0.0, 24.0)
    """Allowed UTC hour window ``[from, to)`` for fault starts."""
    min_gap_s: float = 600.0
    """Quiet time between consecutive faults on the same device."""


def generate_schedule(
    devices: Sequence[DeviceSpec],
    *,
    seed: int,
    start: float,
    end: float,
    params: FaultParams | None = None,
    source: Literal["schedule", "backfill", "dataset"] = "schedule",
) -> list[Fault]:
    """Poisson fault arrivals per device, at most one active fault per device."""
    p = params or FaultParams()
    rate_per_s = p.per_device_per_day / 86_400.0
    kinds = [k for k, w in p.weights.items() if w > 0]
    weights = [p.weights[k] for k in kinds]
    faults: list[Fault] = []
    if rate_per_s <= 0 or not kinds:
        return faults
    for device in devices:
        rng = random.Random(hash64(seed, stable_id(device.name)))  # noqa: S311 - simulation
        t = start
        while True:
            t += rng.expovariate(rate_per_s)
            if t >= end:
                break
            hour = (t % 86_400.0) / 3600.0
            if not p.start_hours[0] <= hour < p.start_hours[1]:
                continue
            kind = rng.choices(kinds, weights=weights)[0]
            low, high = p.durations_s[kind]
            duration = rng.uniform(low, high)
            interface = rng.choice(device.interfaces).name if kind in INTERFACE_FAULTS else None
            faults.append(
                Fault(
                    id=f"{device.name}-{int(t)}-{kind.value}",
                    kind=kind,
                    device=device.name,
                    interface=interface,
                    start=t,
                    end=t + duration,
                    magnitude=round(rng.uniform(*p.magnitude), 3),
                    source=source,
                )
            )
            t += duration + p.min_gap_s
    faults.sort(key=lambda f: f.start)
    return faults
