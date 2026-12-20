from __future__ import annotations

import itertools
import statistics
from datetime import UTC, datetime

import pytest

from netsight_common.synth import (
    DailyProfile,
    DeviceModel,
    Fault,
    FaultKind,
    FaultParams,
    generate_schedule,
    make_fleet,
)
from netsight_common.synth.noise import gaussian, uniform, value_noise

# A Wednesday, 00:00 UTC
T0 = datetime(2026, 12, 16, tzinfo=UTC).timestamp()
SEED = 42


def test_noise_is_deterministic_and_well_distributed() -> None:
    assert gaussian(1, 2, 3) == gaussian(1, 2, 3)
    assert gaussian(1, 2, 3) != gaussian(1, 2, 4)
    values = [gaussian(SEED, 7, i) for i in range(5000)]
    assert abs(statistics.fmean(values)) < 0.06
    assert 0.94 < statistics.pstdev(values) < 1.06
    assert all(0.0 <= uniform(SEED, i) < 1.0 for i in range(1000))


def test_value_noise_is_continuous() -> None:
    a = value_noise(SEED, 1, 1000.0, 300.0)
    b = value_noise(SEED, 1, 1000.5, 300.0)
    assert abs(a - b) < 0.05


def test_daily_profile_peaks_at_peak_hour_and_dips_on_weekends() -> None:
    profile = DailyProfile(base=100.0, amplitude=0.5, peak_hour=15.0)
    assert profile.shape(T0 + 15 * 3600) == pytest.approx(1.5)
    assert profile.shape(T0 + 3 * 3600) == pytest.approx(0.5)
    saturday = T0 + 3 * 86_400
    assert profile.shape(saturday + 15 * 3600) == pytest.approx(1.5 * 0.75)


def test_fleet_is_deterministic_and_varied() -> None:
    fleet = make_fleet(8, seed=SEED)
    assert fleet == make_fleet(8, seed=SEED)
    assert fleet != make_fleet(8, seed=SEED + 1)
    assert [d.name for d in fleet[:4]] == [
        "core-rtr-01",
        "edge-rtr-02",
        "dist-sw-03",
        "access-sw-04",
    ]
    assert len({d.interfaces[0].rx.base for d in fleet}) == len(fleet)
    assert all(len(d.interfaces) == 4 for d in fleet)


@pytest.fixture
def model() -> DeviceModel:
    return DeviceModel(make_fleet(1, seed=SEED)[0], seed=SEED)


def test_baseline_values_are_plausible(model: DeviceModel) -> None:
    for hour in range(24):
        state = model.state_at(T0 + hour * 3600)
        assert 0.5 <= state.cpu_pct <= 99.5
        assert 1.0 <= state.mem_used_pct <= 99.5
        assert state.rtt_ms > 0
        for spec in model.spec.interfaces:
            iface = state.interfaces[spec.name]
            assert iface.oper_up
            assert 0 <= iface.in_bps <= spec.speed_bps
            assert iface.in_errors_ps >= 0


def test_state_is_a_pure_function_of_time(model: DeviceModel) -> None:
    assert model.state_at(T0 + 1234.5) == model.state_at(T0 + 1234.5)


def _fault(kind: FaultKind, model: DeviceModel, magnitude: float = 1.0) -> Fault:
    return Fault(
        id="f1",
        kind=kind,
        device=model.spec.name,
        interface=model.spec.interfaces[1].name,
        start=T0,
        end=T0 + 3600,
        magnitude=magnitude,
    )


def test_link_down_zeroes_the_interface(model: DeviceModel) -> None:
    fault = _fault(FaultKind.LINK_DOWN, model)
    iface = model.state_at(T0 + 60, [fault]).interfaces[fault.interface or ""]
    assert not iface.oper_up
    assert iface.in_bps == iface.out_bps == 0.0
    other = model.state_at(T0 + 60, [fault]).interfaces[model.spec.interfaces[0].name]
    assert other.oper_up
    after = model.state_at(T0 + 3600, [fault]).interfaces[fault.interface or ""]
    assert after.oper_up


def test_flapping_alternates_between_down_and_up(model: DeviceModel) -> None:
    fault = _fault(FaultKind.FLAPPING, model)
    states = [
        model.state_at(T0 + s, [fault]).interfaces[fault.interface or ""].oper_up
        for s in range(0, 120, 2)
    ]
    assert any(states)
    assert not all(states)


def test_saturation_pushes_utilisation_and_latency_up(model: DeviceModel) -> None:
    fault = _fault(FaultKind.SATURATION, model)
    spec = model.spec.interface(fault.interface)
    base = model.state_at(T0 + 60)
    hit = model.state_at(T0 + 60, [fault])
    assert hit.interfaces[spec.name].out_bps / spec.speed_bps > 0.9
    assert hit.rtt_ms > base.rtt_ms + 10
    assert hit.loss_pct > base.loss_pct


def test_packet_loss_raises_loss(model: DeviceModel) -> None:
    fault = _fault(FaultKind.PACKET_LOSS, model, magnitude=0.5)
    assert model.state_at(T0 + 60, [fault]).loss_pct >= 17.5


def test_degradation_ramps_up_gradually(model: DeviceModel) -> None:
    fault = _fault(FaultKind.DEGRADATION, model)
    early = model.state_at(T0 + 60, [fault]).cpu_pct
    late = model.state_at(T0 + 3500, [fault]).cpu_pct
    assert late > 85
    assert late > early + 30


def test_faults_on_other_devices_are_ignored(model: DeviceModel) -> None:
    fault = _fault(FaultKind.LINK_DOWN, model).model_copy(update={"device": "someone-else"})
    assert model.state_at(T0 + 60, [fault]) == model.state_at(T0 + 60)


def test_fault_ground_truth_labels() -> None:
    fault = Fault(
        id="x", kind=FaultKind.LINK_DOWN, device="d", interface="Gi1/0/2", start=0, end=10
    )
    assert fault.affects("if_oper_up", "Gi1/0/2")
    assert not fault.affects("if_oper_up", "Gi1/0/1")
    assert not fault.affects("cpu_pct", None)
    assert fault.progress(5) == 0.5
    assert fault.active(0)
    assert not fault.active(10)


def test_schedule_is_deterministic_and_respects_parameters() -> None:
    fleet = make_fleet(6, seed=SEED)
    params = FaultParams(per_device_per_day=6, start_hours=(8.0, 18.0), min_gap_s=300)
    start, end = T0, T0 + 7 * 86_400
    schedule = generate_schedule(fleet, seed=SEED, start=start, end=end, params=params)

    assert schedule == generate_schedule(fleet, seed=SEED, start=start, end=end, params=params)
    assert schedule != generate_schedule(fleet, seed=SEED + 1, start=start, end=end, params=params)
    assert len(schedule) > 50
    assert {f.kind for f in schedule} == set(FaultKind)
    for fault in schedule:
        assert 8.0 <= (fault.start % 86_400) / 3600 < 18.0
        assert start <= fault.start < end
        low, high = params.durations_s[fault.kind]
        assert low <= fault.duration <= high
    for device in fleet:
        mine = [f for f in schedule if f.device == device.name]
        assert all(b.start >= a.end + params.min_gap_s for a, b in itertools.pairwise(mine))


def test_schedule_with_zero_rate_is_empty() -> None:
    fleet = make_fleet(2, seed=SEED)
    params = FaultParams(per_device_per_day=0)
    assert generate_schedule(fleet, seed=SEED, start=T0, end=T0 + 86_400, params=params) == []
