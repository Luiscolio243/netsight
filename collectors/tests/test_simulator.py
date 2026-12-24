from __future__ import annotations

import asyncio
import json
import random
import statistics
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from netsight_collectors.agent.config import parse_config
from netsight_collectors.agent.main import Agent
from netsight_collectors.simulator.api import create_app
from netsight_collectors.simulator.cli import agent_config, backfill, backfill_once, load
from netsight_collectors.simulator.config import SimSettings
from netsight_collectors.simulator.faults import DAY_S, FaultManager, UnknownDeviceError
from netsight_collectors.simulator.runtime import Simulator, fleet_for
from netsight_collectors.simulator.samples import AgentMeasurement
from netsight_common.bus import InMemoryBus
from netsight_common.metrics import Metric
from netsight_common.schemas import DeviceInventory, MetricBatch, SyslogBatch, Topic, decode
from netsight_common.synth import DeviceModel, FaultKind, FaultParams, make_fleet

T0 = 1_766_000_000.0  # a fixed instant, so tests do not depend on the wall clock


class Clock:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _settings(tmp_path: Path, **overrides: object) -> SimSettings:
    base = random.randint(20_000, 40_000)  # noqa: S311
    values: dict[str, object] = {
        "devices": 2,
        "bind_host": "127.0.0.1",
        "snmp_base_port": base,
        "echo_base_port": base + 100,
        "syslog_target": "",
        "fault_log": tmp_path / "faults.jsonl",
        "community": "sim-community",
        "v3_auth_key": "sim-auth-key",
        "v3_priv_key": "sim-priv-key",
    }
    values.update(overrides)
    return SimSettings.model_validate(values)


# --------------------------------------------------------------------------- faults
def test_schedule_is_deterministic_per_day(tmp_path: Path) -> None:
    fleet = make_fleet(4, seed=3)
    params = FaultParams(per_device_per_day=6)
    a = FaultManager(fleet, seed=3, params=params)
    b = FaultManager(fleet, seed=3, params=params, log_path=tmp_path / "gt.jsonl")
    day = int(T0 // DAY_S)
    assert a.scheduled_for_day(day) == b.scheduled_for_day(day)
    assert a.scheduled_for_day(day) != a.scheduled_for_day(day + 1)
    b.ensure_schedule(day * DAY_S, day * DAY_S + 10)
    b.ensure_schedule(day * DAY_S, day * DAY_S + 10)  # idempotent
    lines = (tmp_path / "gt.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(b.scheduled_for_day(day)) > 0


def test_inject_and_end_faults(tmp_path: Path) -> None:
    clock = Clock()
    log_path = tmp_path / "gt.jsonl"
    fleet = make_fleet(2, seed=1)
    manager = FaultManager(
        fleet, seed=1, params=FaultParams(per_device_per_day=0), log_path=log_path, clock=clock
    )
    fault = manager.inject(device=fleet[0].name, kind=FaultKind.LINK_DOWN, duration_s=60)
    assert fault.interface == fleet[0].interfaces[0].name
    assert manager.active(T0 + 1) == [fault]
    cpu = manager.inject(
        device=fleet[1].name, kind=FaultKind.DEGRADATION, duration_s=60, interface="ignored"
    )
    assert cpu.interface is None
    clock.t = T0 + 10
    ended = manager.end(fault.id)
    assert ended is not None
    assert ended.end == T0 + 10
    assert manager.active(T0 + 11) == [cpu]
    assert manager.end("nope") is None
    with pytest.raises(UnknownDeviceError):
        manager.inject(device="ghost", kind=FaultKind.SATURATION, duration_s=60)
    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    assert [r["id"] for r in records] == [fault.id, cpu.id, fault.id]
    assert records[-1]["end"] == T0 + 10


# --------------------------------------------------------------------------- direct mode
async def test_backfill_publishes_history_consistent_with_schedule(tmp_path: Path) -> None:
    settings = _settings(tmp_path, faults_per_device_per_day=24)
    bus = InMemoryBus(maxlen=1_000_000)
    published = await backfill(settings, bus, days=0.25, step_s=60.0, end=T0, chunk=100)
    batches = [decode(MetricBatch, raw) for raw in bus.messages(Topic.METRICS)]
    # start is aligned down to a step boundary: ceil(6 h / 60 s) + 1 partial step
    assert published == len(batches) == 2 * 361
    assert {b.device for b in batches} == {s.name for s in fleet_for(settings)}
    assert all(b.source == "sim" for b in batches)
    assert batches[0].ts.timestamp() < batches[-1].ts.timestamp() < T0


async def test_backfill_runs_once_per_marker(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    bus = InMemoryBus(maxlen=1_000_000)
    marker = tmp_path / "state" / "backfill.done"
    first = await backfill_once(settings, bus, days=0.01, step_s=60.0, marker=marker)
    assert first > 0
    assert marker.exists()
    assert await backfill_once(settings, bus, days=0.01, step_s=60.0, marker=marker) == 0
    assert len(bus.messages(Topic.METRICS)) == first


async def test_load_publishes_at_the_requested_rate() -> None:
    bus = InMemoryBus(maxlen=1_000_000)
    result = await load(bus, devices=5, interfaces=2, interval_s=0.05, duration_s=0.3, seed=1)
    batches = [decode(MetricBatch, raw) for raw in bus.messages(Topic.METRICS)]
    assert result["messages"] == len(batches) >= 5 * 4
    assert all(b.device.startswith("load-") for b in batches)
    assert result["samples"] == sum(len(b.samples) for b in batches)


def test_agent_config_is_valid_for_the_agent(tmp_path: Path) -> None:
    settings = _settings(tmp_path, devices=4)
    config = parse_config(agent_config(settings, host="simulator", agent_id="edge-sim"))
    assert [d.name for d in config.devices] == [s.name for s in fleet_for(settings)]
    versions = {d.name: d.snmp.version for d in config.devices}
    assert versions["core-rtr-01"] == "3"
    assert versions["access-sw-04"] == "2c"
    assert config.devices[1].snmp.port == settings.snmp_port(1)
    assert config.devices[1].probe.port == settings.echo_port(1)


# --------------------------------------------------------------------------- live
@pytest.fixture
async def simulator(tmp_path: Path) -> AsyncIterator[Simulator]:
    sim = Simulator(_settings(tmp_path, faults_per_device_per_day=0))
    await sim.start()
    yield sim
    sim.close()


async def test_control_api(simulator: Simulator) -> None:
    client = TestClient(create_app(simulator))
    assert client.get("/healthz").json() == {"status": "ok"}
    devices = client.get("/devices").json()
    assert [d["name"] for d in devices] == [d.spec.name for d in simulator.devices]
    assert all(i["oper_up"] for i in devices[0]["interfaces"])

    target = devices[0]["interfaces"][1]["name"]
    response = client.post(
        "/faults",
        json={"device": devices[0]["name"], "kind": "link_down", "interface": target},
    )
    assert response.status_code == 201
    fault = response.json()
    after = client.get("/devices").json()[0]
    assert {i["name"]: i["oper_up"] for i in after["interfaces"]}[target] is False
    assert [f["id"] for f in client.get("/faults", params={"active": True}).json()] == [fault["id"]]

    assert client.delete(f"/faults/{fault['id']}").status_code == 200
    assert client.get("/faults", params={"active": True}).json() == []
    assert client.delete("/faults/unknown").status_code == 404
    bad = client.post("/faults", json={"device": "ghost", "kind": "link_down"})
    assert bad.status_code == 404
    invalid = client.post("/faults", json={"device": "x", "kind": "meteor"})
    assert invalid.status_code == 422


def test_fault_history_is_regenerated_from_the_schedule(tmp_path: Path) -> None:
    sim = Simulator(_settings(tmp_path, faults_per_device_per_day=6))
    client = TestClient(create_app(sim))
    now = sim.faults.now()
    history = client.get("/faults", params={"since": now - 3 * 86_400}).json()
    assert len(history) > 10  # ~6 per device per day over 3 days
    assert min(f["start"] for f in history) < now - 2 * 86_400
    again = client.get("/faults", params={"since": now - 3 * 86_400}).json()
    assert [f["id"] for f in again] == [f["id"] for f in history]
    capped = client.get("/faults", params={"since": 0}).json()
    assert min(f["end"] for f in capped) > now - 32 * 86_400


async def test_agent_polls_the_live_simulator(tmp_path: Path, free_udp_port: int) -> None:
    settings = _settings(tmp_path, syslog_target=f"127.0.0.1:{free_udp_port}")
    sim = Simulator(settings)
    await sim.start()
    raw = agent_config(settings, host="127.0.0.1", agent_id="edge-test")
    raw["defaults"]["intervals"] = {"snmp_s": 1, "probe_s": 1, "inventory_s": 30}
    raw["defaults"]["snmp"]["timeout_s"] = 1.0
    raw["syslog"] = {"host": "127.0.0.1", "port": free_udp_port, "flush_s": 0.1}
    env = {
        "SNMP_COMMUNITY": "sim-community",
        "SNMP_V3_AUTH_KEY": "sim-auth-key",
        "SNMP_V3_PRIV_KEY": "sim-priv-key",
    }
    bus = InMemoryBus()
    agent = Agent(parse_config(raw), bus, env=env)
    stop = asyncio.Event()
    task = asyncio.create_task(agent.run(stop))
    try:
        await asyncio.sleep(1.2)
        device = sim.devices[0]
        sim.faults.inject(device=device.spec.name, kind=FaultKind.LINK_DOWN, duration_s=60)
        sim.tick()
        await asyncio.sleep(2.0)
    finally:
        stop.set()
        await asyncio.wait_for(task, timeout=10)
        sim.close()

    metrics = [decode(MetricBatch, m) for m in bus.messages(Topic.METRICS)]
    snmp = [b for b in metrics if b.source == "snmp"]
    probes = [b for b in metrics if b.source == "probe"]
    assert {b.device for b in snmp} == {d.spec.name for d in sim.devices}
    assert all(any(s.metric == "snmp_up" and s.value == 1.0 for s in b.samples) for b in snmp)
    assert any(s.metric == "if_in_bps" for b in snmp for s in b.samples)
    assert {b.device for b in probes} == {d.spec.name for d in sim.devices}

    inventories = [decode(DeviceInventory, m) for m in bus.messages(Topic.INVENTORY)]
    assert {i.device for i in inventories} == {d.spec.name for d in sim.devices}

    events = [e for m in bus.messages(Topic.SYSLOG) for e in decode(SyslogBatch, m).events]
    assert any(
        e.device == device.spec.name and "changed state to down" in e.message for e in events
    )
    down = device.spec.interfaces[0].name
    last = [b for b in snmp if b.device == device.spec.name][-1]
    assert {(s.metric, s.interface): s.value for s in last.samples}[("if_oper_up", down)] == 0.0


def test_agent_measurement_adds_the_agents_noise() -> None:
    spec = make_fleet(1, seed=3)[0]
    model = DeviceModel(spec, seed=3)
    measurement = AgentMeasurement(spec, seed=3)
    first = {(s.metric, s.interface): s.value for s in measurement.samples(T0, model.state_at(T0))}
    assert not any(m == Metric.IF_IN_ERRORS_PS for m, _ in first)  # no counter yet
    losses, rtts = [], []
    for k in range(1, 200):
        t = T0 + 60.0 * k
        measured = measurement.samples(t, model.state_at(t))
        values = {(s.metric, s.interface): s.value for s in measured}
        losses.append(values[(Metric.PROBE_LOSS_PCT, None)])
        rtts.append(values.get((Metric.PROBE_RTT_MS, None)))
        assert (2 * values[(Metric.CPU_PCT, None)]) % 1 == 0  # mean of two whole loads
        errors = [v for (m, _), v in values.items() if m == Metric.IF_IN_ERRORS_PS]
        assert errors
        assert all(abs(e * 60 - round(e * 60)) < 1e-9 for e in errors)
    assert set(losses) <= {0.0, 20.0, 40.0, 60.0, 80.0, 100.0}
    exact = model.state_at(T0 + 60.0).rtt_ms
    assert len({round(r, 6) for r in rtts if r is not None}) > 100  # echoes add noise
    assert abs(statistics.fmean(r for r in rtts if r is not None) - exact) < 0.5 * exact


async def test_fake_telegram_keeps_messages_and_photos(simulator: Simulator) -> None:
    client = TestClient(create_app(simulator))
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    sent = client.post(
        "/telegram/bot123:abc/sendPhoto",
        data={"chat_id": "-1001", "caption": "<b>Enlace caído</b>", "parse_mode": "HTML"},
        files={"photo": ("alerta.png", png, "image/png")},
    )
    assert sent.status_code == 200
    assert sent.json()["ok"] is True
    text = client.post(
        "/telegram/bot123:abc/sendMessage", json={"chat_id": -1001, "text": "Resuelta"}
    )
    assert text.status_code == 200
    messages = client.get("/telegram/messages").json()
    assert [m["text"] for m in messages] == ["Resuelta", "<b>Enlace caído</b>"]
    assert messages[1]["photo_bytes"] == len(png)
    assert messages[0]["chat_id"] == "-1001"
    photo = client.get(f"/telegram/messages/{messages[1]['message_id']}/photo")
    assert photo.content == png
    assert photo.headers["content-type"] == "image/png"
    not_png = client.post(
        "/telegram/bot123:abc/sendPhoto",
        data={"chat_id": "-1001"},
        files={"photo": ("x.png", b"GIF89a", "image/png")},
    )
    assert not_png.status_code == 400
    assert client.post("/telegram/bot1/sendMessage", json={"chat_id": 1}).status_code == 400
    assert client.delete("/telegram/messages").status_code == 204
    assert client.get("/telegram/messages").json() == []
