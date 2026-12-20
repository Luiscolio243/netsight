from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import pytest

from netsight_collectors.agent.snmp import oids
from netsight_collectors.agent.snmp.client import SnmpError, SnmpTarget, SnmpValue
from netsight_collectors.agent.snmp.poller import PolledDevice, SnmpPoller

TS = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
TARGET = SnmpTarget(host="192.0.2.1", port=161, version="2c", community="c")


class FakeClient:
    """Serves a mutable dictionary of OID -> value like a device would."""

    def __init__(self) -> None:
        self.values: dict[oids.Oid, SnmpValue] = {}
        self.fail = False

    def set_interface(self, index: int, name: str, **counters: int) -> None:
        self.values[(*oids.IF_NAME, index)] = name
        self.values[(*oids.IF_DESCR, index)] = f"Long {name}"
        self.values[(*oids.IF_OPER_STATUS, index)] = counters.pop("oper", 1)
        self.values[(*oids.IF_HIGH_SPEED, index)] = counters.pop("speed_mbps", 1000)
        columns = {
            "in_octets": oids.IF_HC_IN_OCTETS,
            "out_octets": oids.IF_HC_OUT_OCTETS,
            "in_errors": oids.IF_IN_ERRORS,
            "out_errors": oids.IF_OUT_ERRORS,
            "in_discards": oids.IF_IN_DISCARDS,
            "out_discards": oids.IF_OUT_DISCARDS,
        }
        for key, column in columns.items():
            self.values[(*column, index)] = counters.get(key, 0)

    async def get(
        self, target: SnmpTarget, requested: Sequence[oids.Oid]
    ) -> dict[oids.Oid, SnmpValue]:
        if self.fail:
            raise SnmpError("No SNMP response received before timeout")
        return {oid: self.values.get(oid) for oid in requested}

    async def walk(
        self, target: SnmpTarget, columns: Sequence[oids.Oid]
    ) -> dict[oids.Oid, dict[oids.Oid, SnmpValue]]:
        if self.fail:
            raise SnmpError("timeout")
        return {
            column: {
                oid[len(column) :]: value
                for oid, value in self.values.items()
                if oid[: len(column)] == column
            }
            for column in columns
        }

    def close(self) -> None:
        return


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def client() -> FakeClient:
    c = FakeClient()
    c.values[oids.SYS_UPTIME] = 100_000
    c.values[oids.SYS_NAME] = "core-1"
    c.values[oids.SYS_DESCR] = "Router OS"
    c.values[(*oids.HR_PROCESSOR_LOAD, 1)] = 10
    c.values[(*oids.HR_PROCESSOR_LOAD, 2)] = 30
    c.values[(*oids.HR_STORAGE_TYPE, 1)] = oids.HR_STORAGE_RAM
    c.values[(*oids.HR_STORAGE_UNITS, 1)] = 1024
    c.values[(*oids.HR_STORAGE_SIZE, 1)] = 1000
    c.values[(*oids.HR_STORAGE_USED, 1)] = 250
    c.set_interface(1, "Gi0/1", in_octets=1_000_000, out_octets=0)
    c.set_interface(2, "Gi0/2", oper=2)
    return c


def _values(batch_samples: Sequence[object]) -> dict[tuple[str, str | None], float]:
    return {(s.metric, s.interface): s.value for s in batch_samples}  # type: ignore[attr-defined]


async def test_first_poll_reports_state_but_no_rates(client: FakeClient) -> None:
    poller = SnmpPoller(client, agent_id="a", monotonic=Clock(), now=lambda: TS)
    batch = await poller.poll(PolledDevice(name="core-1", target=TARGET, address="192.0.2.1"))
    values = _values(batch.samples)
    assert batch.source == "snmp"
    assert batch.ts == TS
    assert values[("snmp_up", None)] == 1.0
    assert values[("uptime_s", None)] == 1000.0
    assert values[("cpu_pct", None)] == 20.0
    assert values[("mem_used_pct", None)] == 25.0
    assert values[("if_oper_up", "Gi0/1")] == 1.0
    assert values[("if_oper_up", "Gi0/2")] == 0.0
    assert ("if_in_bps", "Gi0/1") not in values


async def test_second_poll_reports_rates_and_utilisation(client: FakeClient) -> None:
    clock = Clock()
    poller = SnmpPoller(client, agent_id="a", monotonic=clock, now=lambda: TS)
    device = PolledDevice(name="core-1", target=TARGET, address="192.0.2.1")
    await poller.poll(device)
    clock.t = 10.0
    client.values[oids.SYS_UPTIME] = 101_000
    client.set_interface(1, "Gi0/1", in_octets=1_000_000 + 125_000_000, out_octets=0, in_errors=50)
    values = _values((await poller.poll(device)).samples)
    assert values[("if_in_bps", "Gi0/1")] == pytest.approx(100_000_000.0)
    assert values[("if_in_util_pct", "Gi0/1")] == pytest.approx(10.0)
    assert values[("if_out_bps", "Gi0/1")] == 0.0
    assert values[("if_in_errors_ps", "Gi0/1")] == pytest.approx(5.0)


async def test_reboot_drops_the_interval(client: FakeClient) -> None:
    clock = Clock()
    poller = SnmpPoller(client, agent_id="a", monotonic=clock, now=lambda: TS)
    device = PolledDevice(name="core-1", target=TARGET, address="192.0.2.1")
    await poller.poll(device)
    clock.t = 10.0
    client.values[oids.SYS_UPTIME] = 500  # rebooted: uptime went backwards
    client.set_interface(1, "Gi0/1", in_octets=2_000_000)  # would look like +1 MB
    values = _values((await poller.poll(device)).samples)
    assert ("if_in_bps", "Gi0/1") not in values
    clock.t = 20.0
    client.values[oids.SYS_UPTIME] = 1500
    client.set_interface(1, "Gi0/1", in_octets=2_000_000 + 1250)
    values = _values((await poller.poll(device)).samples)
    assert values[("if_in_bps", "Gi0/1")] == pytest.approx(1000.0)


async def test_unreachable_device_reports_snmp_down(client: FakeClient) -> None:
    client.fail = True
    poller = SnmpPoller(client, agent_id="a", now=lambda: TS)
    batch = await poller.poll(PolledDevice(name="core-1", target=TARGET, address="192.0.2.1"))
    assert [(s.metric, s.value) for s in batch.samples] == [("snmp_up", 0.0)]
    assert await poller.inventory(PolledDevice(name="core-1", target=TARGET, address="x")) is None


async def test_interface_filter(client: FakeClient) -> None:
    poller = SnmpPoller(client, agent_id="a", now=lambda: TS)
    device = PolledDevice(
        name="core-1", target=TARGET, address="192.0.2.1", interfaces=frozenset({"Gi0/2"})
    )
    batch = await poller.poll(device)
    assert {s.interface for s in batch.samples if s.interface} == {"Gi0/2"}
    inventory = await poller.inventory(device)
    assert inventory is not None
    assert [i.name for i in inventory.interfaces] == ["Gi0/2"]


async def test_inventory(client: FakeClient) -> None:
    poller = SnmpPoller(client, agent_id="a", now=lambda: TS)
    inventory = await poller.inventory(PolledDevice(name="core-1", target=TARGET, address="x"))
    assert inventory is not None
    assert inventory.sys_name == "core-1"
    assert inventory.sys_descr == "Router OS"
    assert [(i.name, i.index, i.description, i.speed_bps) for i in inventory.interfaces] == [
        ("Gi0/1", 1, "Long Gi0/1", 1_000_000_000),
        ("Gi0/2", 2, "Long Gi0/2", 1_000_000_000),
    ]
