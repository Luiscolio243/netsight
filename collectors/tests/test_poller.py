from __future__ import annotations

from collections.abc import Callable, Sequence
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
        self.before_request: Callable[[], None] = lambda: None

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
        self.before_request()
        if self.fail:
            raise SnmpError("No SNMP response received before timeout")
        return {oid: self.values.get(oid) for oid in requested}

    async def walk(
        self, target: SnmpTarget, columns: Sequence[oids.Oid]
    ) -> dict[oids.Oid, dict[oids.Oid, SnmpValue]]:
        self.before_request()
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


class RunningDevice:
    """A device with steady traffic and errors, polled by an agent that can be suspended:
    the agent's monotonic clock stops while the device's uptime and counters go on."""

    IN_BPS = 80_000.0
    ERRORS_PS = 2.0

    def __init__(self, client: FakeClient) -> None:
        self.client = client
        self.agent_clock = Clock()
        self.uptime_s = 1000.0
        self.advance(0.0)

    def advance(self, seconds: float, *, agent_suspended: bool = False) -> None:
        self.uptime_s += seconds
        if not agent_suspended:
            self.agent_clock.t += seconds
        self.client.values[oids.SYS_UPTIME] = round(self.uptime_s * 100)
        self.client.set_interface(
            1,
            "Gi0/1",
            in_octets=round(self.uptime_s * self.IN_BPS / 8),
            in_errors=round(self.uptime_s * self.ERRORS_PS),
        )


RATE_METRICS = {"if_in_bps", "if_out_bps", "if_in_util_pct", "if_out_util_pct", "if_in_errors_ps",
                "if_out_errors_ps", "if_in_discards_ps", "if_out_discards_ps"}  # fmt: skip
SUSPENSION_S = 321_111.0  # 3.7 days: the wake-up of 2026-12-24


async def test_no_rates_from_an_interval_the_agent_slept_through(client: FakeClient) -> None:
    running = RunningDevice(client)
    poller = SnmpPoller(client, agent_id="a", monotonic=running.agent_clock, now=lambda: TS)
    device = PolledDevice(name="core-1", target=TARGET, address="192.0.2.1")
    await poller.poll(device)
    running.advance(SUSPENSION_S, agent_suspended=True)
    running.advance(15.0)
    woken = _values((await poller.poll(device)).samples)
    assert not RATE_METRICS & {metric for metric, _ in woken}
    assert woken[("snmp_up", None)] == 1.0  # everything that is not a rate is still reported
    assert woken[("if_oper_up", "Gi0/1")] == 1.0
    assert woken[("uptime_s", None)] == pytest.approx(running.uptime_s)
    running.advance(15.0)
    assert not RATE_METRICS & {m for m, _ in _values((await poller.poll(device)).samples)}
    running.advance(15.0)
    values = _values((await poller.poll(device)).samples)
    assert values[("if_in_bps", "Gi0/1")] == pytest.approx(running.IN_BPS)
    assert values[("if_in_errors_ps", "Gi0/1")] == pytest.approx(running.ERRORS_PS)


@pytest.mark.parametrize("request_number", [1, 2, 3])
async def test_suspension_in_the_middle_of_a_poll(client: FakeClient, request_number: int) -> None:
    running = RunningDevice(client)
    poller = SnmpPoller(client, agent_id="a", monotonic=running.agent_clock, now=lambda: TS)
    device = PolledDevice(name="core-1", target=TARGET, address="192.0.2.1")
    await poller.poll(device)
    running.advance(15.0)
    pending = request_number

    def suspend() -> None:
        nonlocal pending
        pending -= 1
        if pending == 0:
            running.advance(SUSPENSION_S, agent_suspended=True)

    client.before_request = suspend
    rates = []
    for _ in range(5):
        values = _values((await poller.poll(device)).samples)
        if ("if_in_bps", "Gi0/1") in values:
            rates.append(values[("if_in_bps", "Gi0/1")])
        running.advance(15.0)
    assert pending < 0
    assert rates[-1] == pytest.approx(running.IN_BPS)
    assert max(rates) == pytest.approx(running.IN_BPS)
    assert min(rates) == pytest.approx(running.IN_BPS)


async def test_rates_use_the_device_clock(client: FakeClient) -> None:
    running = RunningDevice(client)
    poller = SnmpPoller(client, agent_id="a", monotonic=running.agent_clock, now=lambda: TS)
    device = PolledDevice(name="core-1", target=TARGET, address="192.0.2.1")
    await poller.poll(device)
    running.advance(3.0, agent_suspended=True)  # a nap too short to drop the interval
    running.advance(12.0)
    values = _values((await poller.poll(device)).samples)
    assert values[("if_in_bps", "Gi0/1")] == pytest.approx(running.IN_BPS)


async def test_a_reboot_hidden_by_an_outage_drops_the_interval(client: FakeClient) -> None:
    clock = Clock()
    poller = SnmpPoller(client, agent_id="a", monotonic=clock, now=lambda: TS)
    device = PolledDevice(name="core-1", target=TARGET, address="192.0.2.1")
    client.values[oids.SYS_UPTIME] = 1_000
    client.set_interface(1, "Gi0/1", in_octets=1_000)
    await poller.poll(device)
    clock.t = 600.0  # ten minutes unreachable, back up for 60 s: uptime did not go backwards
    client.values[oids.SYS_UPTIME] = 6_000
    client.set_interface(1, "Gi0/1", in_octets=9_000)
    values = _values((await poller.poll(device)).samples)
    assert ("if_in_bps", "Gi0/1") not in values


async def test_without_sysuptime_rates_use_the_agent_clock(client: FakeClient) -> None:
    running = RunningDevice(client)
    poller = SnmpPoller(client, agent_id="a", monotonic=running.agent_clock, now=lambda: TS)
    device = PolledDevice(name="core-1", target=TARGET, address="192.0.2.1")
    seen = []
    for reports_uptime in (False, False, True, True, False, False):
        running.advance(15.0)
        if not reports_uptime:
            del client.values[oids.SYS_UPTIME]
        values = _values((await poller.poll(device)).samples)
        seen.append(values.get(("if_in_bps", "Gi0/1")))
    # Two reads on different clocks have no common interval.
    rate = pytest.approx(running.IN_BPS)
    assert seen == [None, rate, None, rate, None, rate]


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
