"""Online scorer: cold series, opening and closing anomalies, parity with batch."""

from __future__ import annotations

import numpy as np
import pytest

from netsight_ml.alarms import episodes
from netsight_ml.baseline import DAY_S, fit_baseline
from netsight_ml.datasets import SeriesKey
from netsight_ml.families import DEVICE_FAMILIES, Family
from netsight_ml.features import (
    N_FEATURES,
    Z_ROLL,
    StreamingFeatures,
    baseline_track,
    batch_features,
)
from netsight_ml.models import BUNDLE_FORMAT, Bundle, Calibrator, fit_forest, forest_scores
from netsight_ml.online import OnlineScorer

START = 1_767_225_600.0
CPU = SeriesKey("r1", None, "cpu_pct")


def cpu_series(days: float = 3.5) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(5)
    t = START + 15.0 * np.arange(int(days * DAY_S / 15))
    hour = (t % DAY_S) / 3600.0
    return t, 30.0 + 10.0 * np.cos(2 * np.pi * (hour - 14) / 24) + rng.normal(0, 1.0, t.size)


@pytest.fixture(scope="module")
def bundle() -> Bundle:
    t, x = cpu_series()
    track = baseline_track(t, x, [START + 2 * DAY_S], floor=0.5, interval_s=15)
    features, valid = batch_features(x, track, 0.5)
    rows = features[valid]
    forest = fit_forest(rows, seed=3)
    forests = dict.fromkeys(DEVICE_FAMILIES, forest)
    calibrators = {
        "iforest": {"cpu_pct": Calibrator.fit(forest_scores(forest, Family.CPU_MEM, rows))},
        "stl": {"cpu_pct": Calibrator.fit(np.abs(rows[:, 0]))},
        "zscore": {"cpu_pct": Calibrator.fit(np.abs(rows[:, Z_ROLL]))},
    }
    return Bundle(
        forests=forests,
        calibrators=calibrators,
        thresholds={"iforest": 3.0, "stl": 3.0, "zscore": 3.0},
        card={"format": BUNDLE_FORMAT},
    )


def test_cold_series_are_not_scored(bundle: Bundle) -> None:
    scorer = OnlineScorer(bundle)
    result = scorer.score(START, [(CPU, 30.0), (SeriesKey("r1", None, "unknown"), 1.0)])
    assert (result.scored, result.cold, result.transitions) == (0, 1, [])
    assert scorer.cold_series == 1
    with pytest.raises(ValueError, match="online scoring"):
        OnlineScorer(bundle, model="lstm")


@pytest.mark.parametrize("model", ["iforest", "stl", "zscore"])
def test_a_sustained_spike_opens_and_closes_one_anomaly(bundle: Bundle, model: str) -> None:
    t, x = cpu_series()
    baseline = fit_baseline(t, x, START + 2 * DAY_S, floor=0.5)
    assert baseline is not None
    scorer = OnlineScorer(bundle, model=model)
    scorer.set_baseline(CPU, baseline)
    base = int(np.searchsorted(t, START + 2 * DAY_S))
    scorer.warm(CPU, list(t[base - 241 : base]), list(x[base - 241 : base]))
    values = x[base : base + 120].copy()
    values[60:80] += 40.0  # five minutes far above the baseline
    events = []
    for i, value in enumerate(values):
        result = scorer.score(float(t[base + i]), [(CPU, float(value))])
        events.extend((i, tr.kind) for tr in result.transitions)
        if tr_open := [tr for tr in result.transitions if tr.kind == "open"]:
            assert tr_open[0].value > tr_open[0].expected + 30
    assert events[0] == (61, "open")
    assert events[-1][1] == "close"
    assert 80 <= events[-1][0] <= 110
    assert scorer.score(float(t[base]), [(CPU, 30.0)]).scored == 0  # out-of-order sample


def test_online_flags_match_the_batch_path(bundle: Bundle) -> None:
    t, x = cpu_series(days=2.25)  # a quarter of a day scored one sample at a time
    x[-500:-450] += 25.0
    refit = START + 2 * DAY_S
    track = baseline_track(t, x, [refit], floor=0.5, interval_s=15)
    features, valid = batch_features(x, track, 0.5)
    scored = valid & (t >= refit)
    rarity = bundle.rarity("iforest", "cpu_pct", forest_scores(
        bundle.forests[Family.CPU_MEM], Family.CPU_MEM, features[scored]
    ))  # fmt: skip
    batch = [(float(t[scored][e.opened]), "open") for e in episodes(rarity > 3.0)]
    scorer = OnlineScorer(bundle)
    scorer.set_baseline(CPU, track.baselines[0])
    online = []
    first = int(np.searchsorted(t, refit)) - (StreamingFeatures.window - 1)  # same windows
    for i in range(first, t.size):
        result = scorer.score(float(t[i]), [(CPU, float(x[i]))])
        online.extend((tr.at, tr.kind) for tr in result.transitions if tr.kind == "open")
    assert batch
    assert online == batch
    assert features.shape[1] == N_FEATURES


def test_warm_up_fills_the_window_without_opening_anything(bundle: Bundle) -> None:
    t, x = cpu_series()
    baseline = fit_baseline(t, x, START + 2 * DAY_S, floor=0.5)
    assert baseline is not None
    scorer = OnlineScorer(bundle)
    assert scorer.warm(CPU, list(t[:30]), list(x[:30])) == 0  # no baseline yet
    scorer.set_baseline(CPU, baseline)
    base = int(np.searchsorted(t, START + 2 * DAY_S))
    history = list(x[base - 241 : base])
    history[-1] = float("nan")
    assert scorer.warm(CPU, list(t[base - 241 : base]), history) == 240
    assert scorer.cold_series == 1  # one sample short of a full window
    scorer.warm(CPU, [float(t[base])], [float(x[base])])
    assert scorer.cold_series == 0
    result = scorer.score(float(t[base + 1]), [(CPU, float(x[base + 1]))])
    assert result.scored == 1
    assert result.transitions == []
