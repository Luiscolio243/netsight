"""Baseline, features and hysteresis: the online path must agree with the batch path."""

from __future__ import annotations

import numpy as np
import pytest

from netsight_ml.alarms import Hysteresis, episodes
from netsight_ml.baseline import (
    DAY_S,
    Baseline,
    bin_size,
    fit_baseline,
    midnights,
    trimmed_bin_means,
)
from netsight_ml.features import (
    N_FEATURES,
    ZSCORE_WINDOW,
    StreamingFeatures,
    baseline_track,
    batch_features,
    zscore_scores,
)

START = 1_767_225_600.0  # 2026-01-01 00:00 UTC


def daily_series(
    days: float = 4.0, step: float = 15.0, seed: int = 0
) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    t = START + step * np.arange(int(days * DAY_S / step))
    hour = (t % DAY_S) / 3600.0
    x = 100.0 + 30.0 * np.cos(2 * np.pi * (hour - 15.0) / 24.0) + rng.normal(0, 2.0, t.size)
    return t, x


def test_baseline_follows_the_daily_cycle() -> None:
    t, x = daily_series()
    baseline = fit_baseline(t, x, START + 3 * DAY_S, floor=0.1)
    assert baseline is not None
    probe = START + 3 * DAY_S + np.array([15.0, 3.0]) * 3600.0  # 15 h (peak) and 03 h
    expected = baseline.expected(probe)
    assert expected[0] == pytest.approx(130.0, abs=3.0)
    assert expected[1] == pytest.approx(70.0, abs=3.0)
    assert baseline.scale == pytest.approx(2.0, rel=0.2)
    position = baseline.season_position(probe)
    assert -1.0 <= position.min() <= position.max() <= 1.0


def test_baseline_needs_two_days_of_history_and_coverage() -> None:
    t, x = daily_series(days=4)
    assert fit_baseline(t, x, START + 1.5 * DAY_S, floor=0.1) is None
    gap = (t >= START + 0.9 * DAY_S) & (t < START + 2.0 * DAY_S)  # 37 % of the 3-day window
    assert fit_baseline(t[~gap], x[~gap], START + 3 * DAY_S, floor=0.1) is None


def test_flat_series_use_the_scale_floor() -> None:
    t = START + 15.0 * np.arange(int(3 * DAY_S / 15))
    baseline = fit_baseline(t, np.ones(t.size), START + 3 * DAY_S, floor=0.05)
    assert baseline is not None
    assert baseline.scale == pytest.approx(0.05)
    assert baseline.amplitude == pytest.approx(0.0, abs=1e-9)


def error_rate_series(seed: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """Input errors as the agent reports them: a few whole events per 15 s poll."""
    rng = np.random.default_rng(seed)
    t = START + 15.0 * np.arange(int(3 * DAY_S / 15))
    hour = (t % DAY_S) / 3600.0
    per_poll = 15.0 * (0.05 + 0.03 * np.cos(2 * np.pi * (hour - 15.0) / 24.0))
    return t, rng.poisson(per_poll) / 15.0


def as_stored(t: np.ndarray, x: np.ndarray, at: float) -> tuple[np.ndarray, np.ndarray]:
    """What the detector reads back: 5-minute means, then raw samples for the last day."""
    old = t < at - DAY_S
    bucket, inverse = np.unique(np.floor(t[old] / 300.0), return_inverse=True)
    means = np.bincount(inverse, weights=x[old]) / np.bincount(inverse)
    return np.concatenate([bucket * 300.0 + 150.0, t[~old]]), np.concatenate([means, x[~old]])


@pytest.mark.parametrize("hours_ago", [0.1, 5.0, 23.5, 30.0, 60.0])
@pytest.mark.parametrize("count", [1, 2])
def test_an_impossible_sample_does_not_move_the_baseline(hours_ago: float, count: int) -> None:
    at = START + 3 * DAY_S
    t, x = error_rate_series()
    spoiled = x.copy()
    first = int(np.searchsorted(t, at - hours_ago * 3600.0))
    spoiled[first : first + count] = 201_465.0  # the wake-up of 2026-12-24
    clean = fit_baseline(*as_stored(t, x, at), at, floor=0.1)
    fitted = fit_baseline(*as_stored(t, spoiled, at), at, floor=0.1)
    assert clean is not None
    assert fitted is not None
    day = at + np.arange(0.0, DAY_S, 300.0)
    shift = np.abs(fitted.expected(day) - clean.expected(day))
    assert shift.max() < clean.scale  # less than the normal noise: 0.1 errors/s
    assert fitted.scale == pytest.approx(clean.scale, rel=0.05)


def test_bin_means_drop_the_extremes_of_each_bin() -> None:
    values = [
        *([1.0] * 18 + [5.0, 1e6]),  # 20 samples: 10 % is two from each side
        *(2.0, 1e6, 3.0),  # three samples: the middle one
        *(4.0, 8.0),  # too few to tell which one is wrong: plain mean
        7.0,
    ]
    index = np.repeat([0, 1, 2, 4], [20, 3, 2, 1])
    order = np.random.default_rng(0).permutation(index.size)
    means = trimmed_bin_means(index[order], np.array(values)[order], 5)
    np.testing.assert_allclose(means, [1.0, 3.0, 6.0, np.nan, 7.0])


def test_bin_size_and_refit_schedule() -> None:
    assert bin_size(15) == 900
    assert bin_size(1800) == 1800
    assert bin_size(3600) == 3600
    assert bin_size(7000) == 3600
    assert midnights(START + 10, START + 3 * DAY_S) == [START + DAY_S, START + 2 * DAY_S]


def test_streaming_features_match_batch_features() -> None:
    t, x = daily_series(days=5)
    x[int(t.size * 0.8) : int(t.size * 0.8) + 30] += 40.0  # an anomaly, to exercise exceed
    refits = midnights(START + 3 * DAY_S, t[-1] + 1)
    track = baseline_track(t, x, refits, floor=0.1, interval_s=15.0)
    batch, valid = batch_features(x, track, 0.1)
    assert valid.sum() > 0
    stream = StreamingFeatures(0.1)
    bounds = [b.fitted_at for b in track.baselines]
    online = np.full((t.size, N_FEATURES), np.nan)
    for i, (ti, xi) in enumerate(zip(t, x, strict=True)):
        active = max(0, int(np.searchsorted(bounds, ti, side="right")) - 1)
        row = stream.push(float(ti), float(xi), track.baselines[active])
        if row is not None:
            online[i] = row
    np.testing.assert_allclose(online[valid], batch[valid], rtol=1e-6, atol=1e-6)
    assert len(stream) == StreamingFeatures.window


def test_a_failed_refit_keeps_the_previous_baseline() -> None:
    t, x = daily_series(days=5)
    cut = (t < START + 3.2 * DAY_S) | (t > START + 3.9 * DAY_S)  # a gap before day 4
    t, x = t[cut], x[cut]
    track = baseline_track(t, x, [START + 3 * DAY_S, START + 4 * DAY_S], floor=0.1, interval_s=15)
    assert len(track.baselines) == 1  # the day-4 refit lacks coverage
    assert np.isfinite(track.expected[-1])


def test_zscore_compares_with_the_previous_window() -> None:
    x = np.concatenate([np.zeros(ZSCORE_WINDOW), [10.0]])
    x[:ZSCORE_WINDOW:2] = 1.0  # mean 0.5, std 0.5
    scores = zscore_scores(x, floor=0.01)
    assert np.isnan(scores[ZSCORE_WINDOW - 1])
    assert scores[-1] == pytest.approx(19.0)
    assert np.isnan(zscore_scores(np.zeros(10), floor=1.0)).all()


@pytest.mark.parametrize("seed", range(5))
def test_streaming_hysteresis_matches_batch(seed: int) -> None:
    rng = np.random.default_rng(seed)
    flags = rng.random(500) < 0.3
    machine = Hysteresis()
    events = [(i, e) for i, f in enumerate(flags) if (e := machine.update(bool(f)))]
    batch = []
    for ep in episodes(flags):
        batch.append((ep.opened, "open"))
        if ep.closed is not None:
            batch.append((ep.closed, "close"))
    assert events == batch


def test_hysteresis_opens_on_two_of_three_and_closes_after_four_quiet() -> None:
    flags = np.array([1, 0, 0, 1, 0, 1, 1, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 1], dtype=bool)
    # 0 alone: nothing. 3 then 5: opens at 5. Quiet 7-9 (3), flag at 10, quiet 11-14: closes
    # at 14. 15 and 18 are three samples apart: nothing.
    assert [(e.opened, e.closed) for e in episodes(flags)] == [(5, 14)]
    assert episodes(np.zeros(0, dtype=bool)) == []
    assert episodes(np.ones(3, dtype=bool)) == [episodes(np.ones(3, dtype=bool))[0]]


def test_alternating_flags_open_one_anomaly() -> None:
    flags = np.array([i % 2 == 0 for i in range(40)] + [False] * 6)
    assert [(e.opened, e.closed) for e in episodes(flags)] == [(2, 42)]


def test_baseline_is_a_plain_value_object() -> None:
    b = Baseline(fitted_at=0.0, level=5.0, seasonal=np.zeros(96), bin_s=900.0, scale=1.0)
    assert b.period_s == DAY_S
    assert b.expected(np.array([10.0]))[0] == 5.0
