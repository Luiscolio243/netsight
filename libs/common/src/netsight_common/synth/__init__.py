"""Synthetic network behaviour shared by the simulator and the ML dataset generator."""

from __future__ import annotations

from netsight_common.synth.device import (
    DeviceModel,
    DeviceSpec,
    DeviceState,
    InterfaceSpec,
    InterfaceState,
    make_fleet,
)
from netsight_common.synth.faults import AFFECTED_METRICS, INTERFACE_FAULTS, Fault, FaultKind
from netsight_common.synth.schedule import FaultParams, generate_schedule
from netsight_common.synth.traffic import DailyProfile

__all__ = [
    "AFFECTED_METRICS",
    "INTERFACE_FAULTS",
    "DailyProfile",
    "DeviceModel",
    "DeviceSpec",
    "DeviceState",
    "Fault",
    "FaultKind",
    "FaultParams",
    "InterfaceSpec",
    "InterfaceState",
    "generate_schedule",
    "make_fleet",
]
