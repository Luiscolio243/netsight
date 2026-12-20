"""Turns SNMP reads of one device into a :class:`MetricBatch` (and inventory)."""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime

import structlog
from prometheus_client import Counter, Histogram

from netsight_collectors.agent.snmp import oids
from netsight_collectors.agent.snmp.client import SnmpClient, SnmpError, SnmpTarget, SnmpValue
from netsight_collectors.agent.snmp.rates import COUNTER32, COUNTER64, RateTracker
from netsight_common.metrics import Metric
from netsight_common.schemas import DeviceInventory, InterfaceInfo, MetricBatch, Sample
from netsight_common.timeutil import utcnow

log = structlog.stdlib.get_logger(__name__)

POLLS = Counter("netsight_agent_snmp_polls_total", "SNMP polls", ["result"])
POLL_SECONDS = Histogram(
    "netsight_agent_snmp_poll_seconds",
    "Duration of one SNMP poll of one device",
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)

IF_COLUMNS: tuple[oids.Oid, ...] = (
    oids.IF_NAME,
    oids.IF_DESCR,
    oids.IF_OPER_STATUS,
    oids.IF_HIGH_SPEED,
    oids.IF_HC_IN_OCTETS,
    oids.IF_HC_OUT_OCTETS,
    oids.IF_IN_ERRORS,
    oids.IF_OUT_ERRORS,
    oids.IF_IN_DISCARDS,
    oids.IF_OUT_DISCARDS,
)
HOST_COLUMNS: tuple[oids.Oid, ...] = (
    oids.HR_PROCESSOR_LOAD,
    oids.HR_STORAGE_TYPE,
    oids.HR_STORAGE_UNITS,
    oids.HR_STORAGE_SIZE,
    oids.HR_STORAGE_USED,
)

# counter column -> (metric, counter width, multiplier applied to the per-second rate)
_COUNTERS: tuple[tuple[oids.Oid, Metric, int, float], ...] = (
    (oids.IF_HC_IN_OCTETS, Metric.IF_IN_BPS, COUNTER64, 8.0),
    (oids.IF_HC_OUT_OCTETS, Metric.IF_OUT_BPS, COUNTER64, 8.0),
    (oids.IF_IN_ERRORS, Metric.IF_IN_ERRORS_PS, COUNTER32, 1.0),
    (oids.IF_OUT_ERRORS, Metric.IF_OUT_ERRORS_PS, COUNTER32, 1.0),
    (oids.IF_IN_DISCARDS, Metric.IF_IN_DISCARDS_PS, COUNTER32, 1.0),
    (oids.IF_OUT_DISCARDS, Metric.IF_OUT_DISCARDS_PS, COUNTER32, 1.0),
)
_UTILISATION = {Metric.IF_IN_BPS: Metric.IF_IN_UTIL_PCT, Metric.IF_OUT_BPS: Metric.IF_OUT_UTIL_PCT}


@dataclass(frozen=True, slots=True)
class PolledDevice:
    name: str
    target: SnmpTarget
    address: str
    interfaces: frozenset[str] | None = None


@dataclass(slots=True)
class _DeviceMemory:
    uptime_ticks: int | None = None
    interface_names: dict[oids.Oid, str] = field(default_factory=dict)


def _int(value: SnmpValue) -> int | None:
    return value if isinstance(value, int) else None


def _text(value: SnmpValue) -> str | None:
    return value if isinstance(value, str) and value else None


class SnmpPoller:
    def __init__(
        self,
        client: SnmpClient,
        *,
        agent_id: str,
        monotonic: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._client = client
        self._agent_id = agent_id
        self._monotonic = monotonic
        self._now = now
        self._rates = RateTracker()
        self._memory: dict[str, _DeviceMemory] = {}

    async def poll(self, device: PolledDevice) -> MetricBatch:
        ts = self._now()
        started = time.perf_counter()
        try:
            scalars = await self._client.get(device.target, [oids.SYS_UPTIME])
            if_table = await self._client.walk(device.target, IF_COLUMNS)
            host_table = await self._client.walk(device.target, HOST_COLUMNS)
        except SnmpError as exc:
            POLLS.labels("error").inc()
            log.warning("snmp_poll_failed", device=device.name, error=str(exc))
            return self._batch(device, ts, [Sample(metric=Metric.SNMP_UP, value=0.0)])
        finally:
            POLL_SECONDS.observe(time.perf_counter() - started)
        now = self._monotonic()
        memory = self._memory.setdefault(device.name, _DeviceMemory())

        samples = [Sample(metric=Metric.SNMP_UP, value=1.0)]
        uptime = _int(scalars.get(oids.SYS_UPTIME))
        if uptime is not None:
            if memory.uptime_ticks is not None and uptime < memory.uptime_ticks:
                log.info("device_rebooted", device=device.name)
                self._rates.forget(device.name)
            memory.uptime_ticks = uptime
            samples.append(Sample(metric=Metric.UPTIME_S, value=uptime / 100.0))
        samples.extend(self._host_samples(host_table))
        samples.extend(self._interface_samples(device, if_table, now))
        POLLS.labels("ok").inc()
        return self._batch(device, ts, samples)

    async def inventory(self, device: PolledDevice) -> DeviceInventory | None:
        try:
            scalars = await self._client.get(device.target, [oids.SYS_NAME, oids.SYS_DESCR])
            table = await self._client.walk(
                device.target, (oids.IF_NAME, oids.IF_DESCR, oids.IF_HIGH_SPEED)
            )
        except SnmpError as exc:
            log.warning("snmp_inventory_failed", device=device.name, error=str(exc))
            return None
        interfaces = []
        for index in sorted(table[oids.IF_DESCR].keys() | table[oids.IF_NAME].keys()):
            name = self._interface_name(table, index)
            if device.interfaces is not None and name not in device.interfaces:
                continue
            speed = _int(table[oids.IF_HIGH_SPEED].get(index))
            interfaces.append(
                InterfaceInfo(
                    name=name,
                    index=index[0] if len(index) == 1 else None,
                    description=_text(table[oids.IF_DESCR].get(index)),
                    speed_bps=speed * 1_000_000 if speed else None,
                )
            )
        return DeviceInventory(
            device=device.name,
            ts=self._now(),
            agent=self._agent_id,
            address=device.address,
            sys_name=_text(scalars.get(oids.SYS_NAME)),
            sys_descr=_text(scalars.get(oids.SYS_DESCR)),
            interfaces=tuple(interfaces),
        )

    def _batch(self, device: PolledDevice, ts: datetime, samples: list[Sample]) -> MetricBatch:
        return MetricBatch(
            device=device.name, ts=ts, source="snmp", agent=self._agent_id, samples=tuple(samples)
        )

    @staticmethod
    def _interface_name(
        table: Mapping[oids.Oid, Mapping[oids.Oid, SnmpValue]], idx: oids.Oid
    ) -> str:
        return (
            _text(table[oids.IF_NAME].get(idx))
            or _text(table[oids.IF_DESCR].get(idx))
            or f"if{'.'.join(map(str, idx))}"
        )

    @staticmethod
    def _host_samples(table: Mapping[oids.Oid, Mapping[oids.Oid, SnmpValue]]) -> list[Sample]:
        samples = []
        loads = [v for v in table[oids.HR_PROCESSOR_LOAD].values() if isinstance(v, int)]
        if loads:
            samples.append(Sample(metric=Metric.CPU_PCT, value=float(statistics.fmean(loads))))
        for index, kind in table[oids.HR_STORAGE_TYPE].items():
            if kind != oids.HR_STORAGE_RAM:
                continue
            size = _int(table[oids.HR_STORAGE_SIZE].get(index))
            used = _int(table[oids.HR_STORAGE_USED].get(index))
            if size and used is not None:
                samples.append(Sample(metric=Metric.MEM_USED_PCT, value=100.0 * used / size))
            break
        return samples

    def _interface_samples(
        self,
        device: PolledDevice,
        table: Mapping[oids.Oid, Mapping[oids.Oid, SnmpValue]],
        now: float,
    ) -> list[Sample]:
        samples = []
        for index in sorted(table[oids.IF_DESCR].keys() | table[oids.IF_NAME].keys()):
            name = self._interface_name(table, index)
            if device.interfaces is not None and name not in device.interfaces:
                continue
            oper = _int(table[oids.IF_OPER_STATUS].get(index))
            if oper is not None:
                up = 1.0 if oper == oids.IF_OPER_UP else 0.0
                samples.append(Sample(metric=Metric.IF_OPER_UP, value=up, interface=name))
            speed_mbps = _int(table[oids.IF_HIGH_SPEED].get(index))
            for column, metric, bits, factor in _COUNTERS:
                raw = _int(table[column].get(index))
                if raw is None:
                    continue
                rate = self._rates.rate((device.name, index, column), raw, now, bits=bits)
                if rate is None:
                    continue
                value = rate * factor
                samples.append(Sample(metric=metric, value=value, interface=name))
                util_metric = _UTILISATION.get(metric)
                if util_metric is not None and speed_mbps:
                    util = min(100.0, 100.0 * value / (speed_mbps * 1_000_000))
                    samples.append(Sample(metric=util_metric, value=util, interface=name))
        return samples
