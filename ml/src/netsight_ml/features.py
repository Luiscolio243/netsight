"""Window features of one series, computed in batch (training, evaluation) or one sample
at a time (online). Both paths share the definitions below and are tested to agree.

With ``r = x - expected`` and ``z = r / scale`` (each sample uses the baseline active when
it arrived), at sample ``i``:

* ``z_now``: ``z[i]``
* ``z_short``: mean of ``z`` over the last 4 samples
* ``z_long``: mean of ``z`` over the last 20 samples
* ``volatility``: standard deviation of ``x`` over the last 20 samples / scale
* ``change``: (mean of the last 4 ``x``) - (mean of ``x`` 16-19 samples back), / scale
* ``exceed``: share of the last 20 samples with ``|z| > 3``
* ``flips``: share of the last 20 sample-to-sample steps larger than ``3 * scale`` (state
  changes: a flapping link, an on/off pattern)
* ``z_roll``: ``(x[i] - mean) / std`` over the 240 samples before ``i`` (no seasonality;
  ``std`` floored like the baseline scale). Its absolute value is also the score of the
  rolling z-score detector.
* ``season``: position in the daily cycle (``Baseline.season_position``)
"""

from __future__ import annotations

import itertools
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from netsight_ml.baseline import Baseline, bin_size, fit_baseline
from netsight_ml.families import RELATIVE_FLOOR
from netsight_ml.synth_np import Bools, Floats

W_SHORT = 4
W_LONG = 20
EXCEED_Z = 3.0
ZSCORE_WINDOW = 240
FEATURE_NAMES = (
    "z_now",
    "z_short",
    "z_long",
    "volatility",
    "change",
    "exceed",
    "flips",
    "z_roll",
    "season",
)
Z_ROLL = FEATURE_NAMES.index("z_roll")
N_FEATURES = len(FEATURE_NAMES)


@dataclass(slots=True)
class Track:
    """Per-sample baseline values of one series."""

    expected: Floats
    scale: Floats
    season: Floats
    scored: Bools
    """Samples at or after the first successful fit."""
    baselines: list[Baseline]


def baseline_track(
    t: Floats, x: Floats, refits: Sequence[float], *, floor: float, interval_s: float
) -> Track:
    """Refit at every instant of ``refits``; a failed refit keeps the previous baseline.
    Samples before the first fit use it too (they only fill feature windows)."""
    n = t.shape[0]
    expected = np.full(n, np.nan)
    scale = np.full(n, np.nan)
    season = np.full(n, np.nan)
    baselines: list[Baseline] = []
    bin_s = bin_size(interval_s)
    current: Baseline | None = None
    bounds = [*refits, np.inf]
    for at, until in itertools.pairwise(bounds):
        fitted = fit_baseline(t, x, at, floor=floor, bin_s=bin_s)
        if fitted is not None:
            current = fitted
            baselines.append(fitted)
        if current is None:
            continue
        lo = int(np.searchsorted(t, at, side="left"))
        if len(baselines) == 1 and fitted is current:
            lo = 0
        hi = int(np.searchsorted(t, until, side="left"))
        segment = t[lo:hi]
        expected[lo:hi] = current.expected(segment)
        scale[lo:hi] = current.scale
        season[lo:hi] = current.season_position(segment)
    scored = np.zeros(n, dtype=np.bool_)
    if baselines:
        scored[int(np.searchsorted(t, baselines[0].fitted_at, side="left")) :] = True
    return Track(expected, scale, season, scored, baselines)


def _rolling_mean(values: Floats, window: int) -> Floats:
    """Mean of the ``window`` samples ending at each index (NaN before)."""
    out = np.full(values.shape[0], np.nan)
    if values.shape[0] >= window:
        c = np.concatenate([[0.0], np.cumsum(values)])
        out[window - 1 :] = (c[window:] - c[:-window]) / window
    return out


def _rolling_std(values: Floats, window: int) -> Floats:
    centred = values - (values.mean() if values.size else 0.0)
    mean = _rolling_mean(centred, window)
    square = _rolling_mean(centred * centred, window)
    return np.sqrt(np.maximum(0.0, square - mean * mean))


def batch_features(x: Floats, track: Track, floor: float) -> tuple[NDArray[np.float64], Bools]:
    """Feature matrix and the mask of samples that are scored and have full windows."""
    z = (x - track.expected) / track.scale
    mean_x = _rolling_mean(x, W_SHORT)
    change = np.full(x.shape[0], np.nan)
    lag = W_LONG - W_SHORT
    change[lag:] = mean_x[lag:] - mean_x[:-lag]
    step = np.zeros(x.shape[0])  # step[0] never falls in a full window
    step[1:] = (np.abs(np.diff(x)) > EXCEED_Z * track.scale[1:]).astype(np.float64)
    features = np.column_stack(
        [
            z,
            _rolling_mean(z, W_SHORT),
            _rolling_mean(z, W_LONG),
            _rolling_std(x, W_LONG) / track.scale,
            change / track.scale,
            _rolling_mean((np.abs(z) > EXCEED_Z).astype(np.float64), W_LONG),
            _rolling_mean(step, W_LONG),
            rolling_z(x, floor),
            track.season,
        ]
    )
    valid = track.scored & np.all(np.isfinite(features), axis=1)
    return features, valid


def _z_denominator(mean: Floats | float, std: Floats | float, floor: float) -> Floats:
    return np.maximum(np.maximum(std, floor), RELATIVE_FLOOR * np.abs(mean))


def rolling_z(x: Floats, floor: float) -> Floats:
    """``(x - mean) / std`` over the previous ``ZSCORE_WINDOW`` samples (NaN before)."""
    n = x.shape[0]
    out = np.full(n, np.nan)
    if n <= ZSCORE_WINDOW:
        return out
    offset = x.mean()
    centred = x - offset
    mean = _rolling_mean(centred, ZSCORE_WINDOW)
    square = _rolling_mean(centred * centred, ZSCORE_WINDOW)
    std = np.sqrt(np.maximum(0.0, square - mean * mean))
    prev_mean, prev_std = mean[:-1], std[:-1]
    out[1:] = (centred[1:] - prev_mean) / _z_denominator(prev_mean + offset, prev_std, floor)
    return out


def zscore_scores(x: Floats, floor: float) -> Floats:
    """Score of the rolling z-score detector: ``|rolling_z|``."""
    return np.abs(rolling_z(x, floor))


class StreamingFeatures:
    """Online twin of ``batch_features`` for one series."""

    window = ZSCORE_WINDOW + 1
    """Samples needed before the first feature row."""

    def __init__(self, floor: float) -> None:
        self._floor = floor
        self._history: deque[float] = deque(maxlen=ZSCORE_WINDOW + 1)
        self._z: deque[float] = deque(maxlen=W_LONG)
        self._steps: deque[float] = deque(maxlen=W_LONG)

    def __len__(self) -> int:
        return len(self._history)

    def push(self, t: float, x: float, baseline: Baseline) -> NDArray[np.float64] | None:
        """Add one sample; its features once the windows are full."""
        at = np.array([t])
        z = (x - float(baseline.expected(at)[0])) / baseline.scale
        if self._history:
            self._steps.append(float(abs(x - self._history[-1]) > EXCEED_Z * baseline.scale))
        self._history.append(x)
        self._z.append(z)
        if len(self._history) < self.window:
            return None
        history = np.fromiter(self._history, dtype=np.float64, count=self.window)
        before, xs = history[:-1], history[-W_LONG:]
        zs = np.fromiter(self._z, dtype=np.float64, count=W_LONG)
        mean = float(before.mean())
        z_roll = (x - mean) / float(_z_denominator(mean, float(before.std()), self._floor))
        return np.array(
            [
                z,
                zs[-W_SHORT:].mean(),
                zs.mean(),
                xs.std() / baseline.scale,
                (xs[-W_SHORT:].mean() - xs[:W_SHORT].mean()) / baseline.scale,
                float(np.mean(np.abs(zs) > EXCEED_Z)),
                float(np.mean(np.fromiter(self._steps, dtype=np.float64, count=W_LONG))),
                z_roll,
                float(baseline.season_position(at)[0]),
            ]
        )
