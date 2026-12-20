"""Fault bookkeeping for the simulator: scheduled faults, manual injections, ground truth.

The schedule of a UTC day is a pure function of ``(seed, day)``, so a restarted simulator
and the history backfill agree on which faults happened when. Every fault is appended
to a JSON Lines ground-truth log (the last record for an id wins), used to measure
detection delay.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import structlog

from netsight_common.synth import (
    INTERFACE_FAULTS,
    DeviceSpec,
    Fault,
    FaultKind,
    FaultParams,
    generate_schedule,
)
from netsight_common.synth.noise import hash64

log = structlog.stdlib.get_logger(__name__)

DAY_S = 86_400


class UnknownDeviceError(KeyError):
    pass


class FaultManager:
    def __init__(
        self,
        devices: Sequence[DeviceSpec],
        *,
        seed: int,
        params: FaultParams,
        log_path: Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._devices = {d.name: d for d in devices}
        self._seed = seed
        self._params = params
        self._log_path = log_path
        self._clock = clock
        self._faults: dict[str, Fault] = {}
        self._days: set[int] = set()
        self._lock = threading.Lock()

    # -- schedule --------------------------------------------------------------------------
    def scheduled_for_day(self, day: int) -> list[Fault]:
        return generate_schedule(
            list(self._devices.values()),
            seed=hash64(self._seed, day),
            start=day * DAY_S,
            end=(day + 1) * DAY_S,
            params=self._params,
        )

    def ensure_schedule(self, start: float, end: float) -> None:
        """Load the scheduled faults of every UTC day overlapping ``[start, end]``."""
        for day in range(math.floor(start / DAY_S), math.floor(end / DAY_S) + 1):
            if day in self._days:
                continue
            self._days.add(day)
            for fault in self.scheduled_for_day(day):
                self._store(fault)

    # -- manual control -------------------------------------------------------------------
    def inject(
        self,
        *,
        device: str,
        kind: FaultKind,
        duration_s: float,
        interface: str | None = None,
        magnitude: float = 1.0,
    ) -> Fault:
        spec = self._devices.get(device)
        if spec is None:
            raise UnknownDeviceError(device)
        interface = spec.interface(interface).name if kind in INTERFACE_FAULTS else None
        now = self._clock()
        fault = Fault(
            id=f"{device}-{int(now * 1000)}-{kind.value}-manual",
            kind=kind,
            device=device,
            interface=interface,
            start=now,
            end=now + duration_s,
            magnitude=magnitude,
            source="manual",
        )
        self._store(fault)
        log.info("fault_injected", fault_id=fault.id, kind=kind.value, device=device)
        return fault

    def end(self, fault_id: str) -> Fault | None:
        fault = self._faults.get(fault_id)
        if fault is None:
            return None
        now = self._clock()
        if fault.end > now:
            fault = fault.model_copy(update={"end": max(fault.start, now)})
            self._store(fault)
            log.info("fault_ended", fault_id=fault.id)
        return fault

    # -- queries --------------------------------------------------------------------------
    def now(self) -> float:
        return self._clock()

    def active(self, t: float) -> list[Fault]:
        return [f for f in self._faults.values() if f.active(t)]

    def between(self, start: float, end: float) -> list[Fault]:
        """Faults overlapping ``[start, end)``, ordered by start."""
        found = [f for f in self._faults.values() if f.start < end and f.end > start]
        return sorted(found, key=lambda f: f.start)

    def get(self, fault_id: str) -> Fault | None:
        return self._faults.get(fault_id)

    def _store(self, fault: Fault) -> None:
        self._faults[fault.id] = fault
        if self._log_path is None:
            return
        with self._lock:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(fault.model_dump_json() + "\n")
