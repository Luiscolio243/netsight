"""Measurement model, splits, calibration and the model bundle."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import numpy as np
import pytest

from netsight_ml.datasets import (
    PROBE_COUNT,
    SPLITS,
    SeriesKey,
    _counter_rate,
    _probe,
    device_dataset,
    generate,
)
from netsight_ml.families import FAMILY_OF, SCORED_METRICS, Family, scale_floor
from netsight_ml.models import BUNDLE_FORMAT, Bundle, Calibrator, fit_forest, forest_scores


def test_counter_rates_are_quantised_like_snmp_counters() -> None:
    rng = np.random.default_rng(0)
    rate = _counter_rate(np.full(1000, 0.02), 15.0, rng)
    assert rate.shape == (999,)
    assert set(np.round(rate * 15)).issubset({0.0, 1.0})
    assert rate.mean() == pytest.approx(0.02, rel=0.1)


def test_probe_model() -> None:
    rng = np.random.default_rng(1)
    n = 20_000
    loss, rtt, jitter = _probe(np.full(n, 10.0), np.full(n, 2.0), np.full(n, 20.0), rng)
    assert set(np.unique(loss)).issubset({100.0 * k / PROBE_COUNT for k in range(6)})
    assert loss.mean() == pytest.approx(20.0, rel=0.05)
    assert np.nanmean(rtt) == pytest.approx(10.0, rel=0.02)
    # E|a - b| for two N(0, 2) draws is 2 * 2 / sqrt(pi).
    assert np.nanmean(jitter) == pytest.approx(4.0 / np.sqrt(np.pi), rel=0.05)
    all_lost = _probe(np.ones(3), np.ones(3), np.full(3, 100.0), rng)
    assert np.isnan(all_lost[1]).all()
    assert np.isnan(all_lost[2]).all()


def test_splits_differ_in_seeds_and_parameters() -> None:
    train, validation, test = SPLITS["train"], SPLITS["validation"], SPLITS["test"]
    assert len({train.fault_seed, validation.fault_seed, test.fault_seed}) == 3
    assert len({train.fleet_seed, validation.fleet_seed, test.fleet_seed}) == 3
    assert train.params == validation.params
    assert test.params.magnitude != train.params.magnitude
    assert test.params.start_hours != train.params.start_hours
    assert test.params.durations_s != train.params.durations_s


def test_a_small_split_is_deterministic() -> None:
    spec = dataclasses.replace(SPLITS["test"], devices=1, warmup_days=0, days=1)
    first, second = generate(spec), generate(spec)
    assert [s.key for s in first.series] == [s.key for s in second.series]
    assert all(np.array_equal(a.x, b.x) for a, b in zip(first.series, second.series, strict=True))
    assert {s.key.metric for s in first.series} == SCORED_METRICS
    assert first.scored_faults == [f for f in first.faults if f.start < spec.end_s]
    device, series, faults = device_dataset(spec, 0)
    assert device.name == "core-rtr-01"
    assert all(f.device == device.name for f in faults)
    probes = [s for s in series if s.key.metric.startswith("probe_")]
    assert {s.interval_s for s in probes} == {10.0}


def test_series_key_and_families() -> None:
    assert SeriesKey("r1", "Te0/0/1", "if_in_bps").label() == "r1/Te0/0/1:if_in_bps"
    assert SeriesKey("r1", None, "cpu_pct").label() == "r1:cpu_pct"
    assert FAMILY_OF["probe_loss_pct"] is Family.LOSS
    assert scale_floor("unknown") == pytest.approx(1e-9)


def test_calibrator_maps_scores_to_rarity() -> None:
    rng = np.random.default_rng(2)
    calibrator = Calibrator.fit(rng.random(10_000))
    assert calibrator.max_rarity == pytest.approx(4.0)
    rarity = calibrator(np.array([-1.0, 0.5, 0.99, 5.0]))
    assert rarity[0] == 0.0
    assert rarity[1] == pytest.approx(np.log10(2), abs=0.05)
    assert rarity[2] == pytest.approx(2.0, abs=0.1)
    assert rarity[3] == calibrator.max_rarity
    ties = Calibrator.fit(np.concatenate([np.zeros(9_900), np.ones(100)]))
    assert ties(np.array([0.0]))[0] < 0.1
    assert ties(np.array([1.0]))[0] > 1.9
    empty = Calibrator.fit(np.array([np.nan]))
    assert empty(np.array([3.0]))[0] == 0.0


def test_forest_scores_deduplicate_discrete_rows() -> None:
    rng = np.random.default_rng(3)
    rows = np.repeat(rng.normal(size=(50, 7)), 20, axis=0)
    forest = fit_forest(rows, seed=1)
    fast = forest_scores(forest, Family.LINK, rows)
    plain = forest_scores(forest, Family.TRAFFIC, rows)
    np.testing.assert_allclose(fast, plain)
    assert forest_scores(forest, Family.LINK, np.zeros((0, 7))).shape == (0,)


def test_bundle_round_trip(tmp_path: Path) -> None:
    forest = fit_forest(np.random.default_rng(4).normal(size=(300, 7)), seed=1)
    bundle = Bundle(
        forests={Family.CPU_MEM: forest},
        calibrators={"iforest": {Family.CPU_MEM: Calibrator.fit(np.arange(100.0))}},
        thresholds={"iforest": 2.5},
        card={"format": BUNDLE_FORMAT},
    )
    path = bundle.save(tmp_path / "model")
    assert (tmp_path / "model" / "model-card.json").exists()
    loaded = Bundle.load(path)
    assert loaded.thresholds == {"iforest": 2.5}
    assert loaded.rarity("iforest", Family.CPU_MEM, np.array([99.0]))[0] == pytest.approx(2.0)
    old = dataclasses.replace(bundle, card={"format": 0})
    old.save(tmp_path / "old")
    with pytest.raises(ValueError, match="format"):
        Bundle.load(tmp_path / "old" / "bundle.joblib")
    import joblib  # noqa: PLC0415

    joblib.dump({"not": "a bundle"}, tmp_path / "x.joblib")
    with pytest.raises(TypeError):
        Bundle.load(tmp_path / "x.joblib")
