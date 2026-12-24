"""The real agent SNMP stack against the simulator's real SNMP agent, over UDP."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from netsight_collectors.agent.snmp import oids
from netsight_collectors.agent.snmp.client import PysnmpClient, SnmpError, SnmpTarget
from netsight_collectors.agent.snmp.poller import IF_COLUMNS, PolledDevice, SnmpPoller
from netsight_collectors.simulator.snmp_agent import (
    DeviceCounters,
    SnmpCredentials,
    VirtualSnmpAgent,
    build_mib,
)
from netsight_common.synth import DeviceModel, make_fleet

T0 = 1_766_000_000.0
CREDS = SnmpCredentials(
    community="test-community",
    v3_user="netsight",
    v3_auth_key="test-auth-key",
    v3_priv_key="test-priv-key",
)


@pytest.fixture
async def device(free_udp_port: int) -> AsyncIterator[tuple[VirtualSnmpAgent, DeviceModel]]:
    spec = make_fleet(1, seed=7)[0]
    agent = VirtualSnmpAgent(spec.name, host="127.0.0.1", port=free_udp_port, credentials=CREDS)
    await agent.start()
    yield agent, DeviceModel(spec, seed=7)
    agent.stop()


@pytest.fixture
async def client() -> AsyncIterator[PysnmpClient]:
    c = PysnmpClient()
    yield c
    c.close()


def _target(agent: VirtualSnmpAgent, version: str, **kw: str) -> SnmpTarget:
    base: dict[str, object] = {
        "host": "127.0.0.1",
        "port": agent.port,
        "timeout_s": 1.0,
        "retries": 0,
    }
    if version == "2c":
        base |= {"version": "2c", "community": CREDS.community}
    else:
        base |= {
            "version": "3",
            "user": CREDS.v3_user,
            "auth_key": CREDS.v3_auth_key,
            "priv_key": CREDS.v3_priv_key,
        }
    base |= kw
    return SnmpTarget(**base)  # type: ignore[arg-type]


@pytest.mark.parametrize("version", ["2c", "3"])
async def test_get_and_bulk_walk(
    device: tuple[VirtualSnmpAgent, DeviceModel], client: PysnmpClient, version: str
) -> None:
    agent, model = device
    agent.mib.update(build_mib(model.spec, model.state_at(T0), DeviceCounters(), 4242))
    target = _target(agent, version)

    scalars = await client.get(target, [oids.SYS_UPTIME, oids.SYS_NAME, (1, 3, 6, 1, 9, 9, 9)])
    assert scalars[oids.SYS_UPTIME] == 4242
    assert scalars[oids.SYS_NAME] == model.spec.name
    assert scalars[(1, 3, 6, 1, 9, 9, 9)] is None

    table = await client.walk(target, IF_COLUMNS)
    names = [i.name for i in model.spec.interfaces]
    assert list(table[oids.IF_NAME].values()) == names
    assert all(len(table[column]) == len(names) for column in IF_COLUMNS)


async def test_wrong_credentials_time_out(
    device: tuple[VirtualSnmpAgent, DeviceModel], client: PysnmpClient
) -> None:
    agent, model = device
    agent.mib.update(build_mib(model.spec, model.state_at(T0), DeviceCounters(), 1))
    with pytest.raises(SnmpError):
        await client.get(_target(agent, "2c", community="wrong"), [oids.SYS_UPTIME])
    with pytest.raises(SnmpError):
        await client.get(_target(agent, "3", auth_key="wrong-auth-key"), [oids.SYS_UPTIME])


async def test_poller_rates_match_the_simulated_traffic(
    device: tuple[VirtualSnmpAgent, DeviceModel], client: PysnmpClient
) -> None:
    agent, model = device
    counters = DeviceCounters()
    clock = {"t": 0.0}
    poller = SnmpPoller(client, agent_id="test", monotonic=lambda: clock["t"])
    polled = PolledDevice(name=model.spec.name, target=_target(agent, "3"), address="127.0.0.1")

    state = model.state_at(T0)
    agent.mib.update(build_mib(model.spec, state, counters, 100))
    await poller.poll(polled)

    counters.advance(state, 30.0)  # 30 simulated seconds at the current rates
    clock["t"] = 30.0
    agent.mib.update(build_mib(model.spec, state, counters, 3100))
    batch = await poller.poll(polled)

    rates = {(s.metric, s.interface): s.value for s in batch.samples}
    for iface in model.spec.interfaces:
        expected = state.interfaces[iface.name].in_bps
        assert rates[("if_in_bps", iface.name)] == pytest.approx(expected, rel=1e-6, abs=8.0)
    assert rates[("snmp_up", None)] == 1.0
    assert rates[("cpu_pct", None)] == pytest.approx(state.cpu_pct, abs=1.0)
    assert rates[("mem_used_pct", None)] == pytest.approx(state.mem_used_pct, abs=0.1)


async def test_waking_up_after_days_suspended_reports_no_false_rates(
    device: tuple[VirtualSnmpAgent, DeviceModel], client: PysnmpClient
) -> None:
    agent, model = device
    state = model.state_at(T0)
    counters = DeviceCounters()
    clock = {"agent": 0.0, "device": 1000.0}
    poller = SnmpPoller(client, agent_id="test", monotonic=lambda: clock["agent"])
    polled = PolledDevice(name=model.spec.name, target=_target(agent, "2c"), address="127.0.0.1")

    async def poll_after(device_s: float, agent_s: float) -> dict[tuple[str, str | None], float]:
        counters.advance(state, device_s)
        clock["device"] += device_s
        clock["agent"] += agent_s
        agent.mib.update(build_mib(model.spec, state, counters, round(clock["device"] * 100)))
        return {(s.metric, s.interface): s.value for s in (await poller.poll(polled)).samples}

    await poll_after(15.0, 15.0)
    for woken in (await poll_after(321_111.0, 14.4), await poll_after(15.0, 15.0)):
        assert woken[("snmp_up", None)] == 1.0
        assert not [key for key in woken if key[0] in {"if_in_bps", "if_in_errors_ps"}]
    rates = await poll_after(15.0, 15.0)
    for iface in model.spec.interfaces:
        expected = state.interfaces[iface.name].in_bps
        assert rates[("if_in_bps", iface.name)] == pytest.approx(expected, rel=1e-6, abs=8.0)
