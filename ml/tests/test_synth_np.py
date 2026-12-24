"""The vectorised model must reproduce the scalar one, fault effects included."""

from __future__ import annotations

import random

import numpy as np
import pytest

from netsight_common.synth import DeviceModel, Fault, FaultKind, make_fleet
from netsight_ml.synth_np import DeviceModelNp

T0 = 1_797_000_000.0  # a Friday: the 4-day axis spans a weekend


def _instants(n: int, seed: int) -> np.ndarray:
    rng = random.Random(seed)  # noqa: S311 - test data, not secrets
    return np.array(sorted(T0 + rng.uniform(0, 4 * 86_400) for _ in range(n)))


def _faults(device: str, iface: str) -> list[Fault]:
    day = 86_400.0
    return [
        Fault(id="a", kind=FaultKind.LINK_DOWN, device=device, interface=iface,
              start=T0 + 0.1 * day, end=T0 + 0.3 * day, magnitude=0.8),
        Fault(id="b", kind=FaultKind.FLAPPING, device=device, interface=iface,
              start=T0 + 0.5 * day, end=T0 + 0.8 * day, magnitude=0.6),
        Fault(id="c", kind=FaultKind.SATURATION, device=device, interface=iface,
              start=T0 + 1.1 * day, end=T0 + 1.4 * day, magnitude=0.7),
        Fault(id="d", kind=FaultKind.PACKET_LOSS, device=device,
              start=T0 + 1.6 * day, end=T0 + 1.9 * day, magnitude=0.9),
        Fault(id="e", kind=FaultKind.DEGRADATION, device=device,
              start=T0 + 2.2 * day, end=T0 + 3.0 * day, magnitude=1.0),
        Fault(id="f", kind=FaultKind.LINK_DOWN, device="other", interface=iface,
              start=T0, end=T0 + 4 * day),
    ]  # fmt: skip


@pytest.mark.parametrize("index", [0, 2])
def test_vectorised_states_match_the_scalar_model(index: int) -> None:
    spec = make_fleet(4, seed=7)[index]
    faults = _faults(spec.name, spec.interfaces[1].name)
    scalar = DeviceModel(spec, seed=99)
    vector = DeviceModelNp(spec, seed=99).states(t := _instants(400, index), faults)
    for i, ti in enumerate(t):
        state = scalar.state_at(float(ti), faults)
        expected = [state.cpu_pct, state.mem_used_pct, state.rtt_ms, state.jitter_ms,
                    state.loss_pct]  # fmt: skip
        got = [vector.cpu_pct[i], vector.mem_used_pct[i], vector.rtt_ms[i],
               vector.jitter_ms[i], vector.loss_pct[i]]  # fmt: skip
        assert got == pytest.approx(expected, rel=1e-9, abs=1e-9)
        for name, iface in state.interfaces.items():
            arrays = vector.interfaces[name]
            assert bool(arrays.oper_up[i]) is iface.oper_up
            assert [
                arrays.in_bps[i],
                arrays.out_bps[i],
                arrays.in_errors_ps[i],
                arrays.out_errors_ps[i],
                arrays.in_discards_ps[i],
                arrays.out_discards_ps[i],
            ] == pytest.approx(
                [
                    iface.in_bps,
                    iface.out_bps,
                    iface.in_errors_ps,
                    iface.out_errors_ps,
                    iface.in_discards_ps,
                    iface.out_discards_ps,
                ],
                rel=1e-9,
                abs=1e-9,
            )


def test_zero_length_degradation_is_fully_applied() -> None:
    spec = make_fleet(1, seed=1)[0]
    fault = Fault(id="z", kind=FaultKind.DEGRADATION, device=spec.name, start=T0, end=T0)
    states = DeviceModelNp(spec, seed=1).states(np.array([T0]), [fault])
    baseline = DeviceModelNp(spec, seed=1).states(np.array([T0]))
    assert states.cpu_pct[0] == baseline.cpu_pct[0]  # the fault is not active at its end
