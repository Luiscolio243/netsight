"""Expected value of a series from a daily STL decomposition, refitted once a day.

At a refit instant ``at`` the series history ``[at - 3 d, at)`` is averaged into 15-minute
bins and decomposed with robust STL (period one day). Each bin is a trimmed mean, so one
impossible sample cannot move it (ADR-0015); robust STL alone does not absorb a bin that is
thousands of times off. Until the next refit the expected value is
``level + seasonal(time of day)``: ``level`` is the last trend value and the seasonal
profile is the last day of the seasonal component. The noise ``scale`` is the median
absolute deviation of the raw residuals over the last day (robust to the faults the history
contains), floored per metric so flat series do not divide by zero.

The online detector and the offline evaluation both call ``fit_baseline``; they differ
only in when the first fit happens (startup instead of midnight).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np
from numpy.typing import NDArray
from statsmodels.tsa.seasonal import STL

from netsight_ml.families import RELATIVE_FLOOR
from netsight_ml.synth_np import Floats

DAY_S = 86_400.0
BIN_S = 900.0
HISTORY_S = 3 * DAY_S
MIN_HISTORY_S = 2 * DAY_S
SCALE_WINDOW_S = DAY_S
MAD_TO_STD = 1.4826
MIN_COVERAGE = 0.8
"""Share of 15-minute bins that must hold data."""
TRIM_SHARE = 0.1
"""Share of the samples of a bin dropped from each end before averaging, at least one."""
MIN_TRIMMED = 3
"""Smaller bins are averaged whole: two samples cannot tell which one is wrong."""


@dataclass(frozen=True, slots=True)
class Baseline:
    fitted_at: float
    level: float
    seasonal: Floats
    """Seasonal value of each bin of the day, at the bin centre."""
    bin_s: float
    scale: float

    @property
    def period_s(self) -> float:
        return float(self.bin_s * self.seasonal.shape[0])

    @property
    def amplitude(self) -> float:
        return float(np.max(np.abs(self.seasonal))) if self.seasonal.size else 0.0

    def seasonal_at(self, t: Floats) -> Floats:
        n = self.seasonal.shape[0]
        position = (t % self.period_s) / self.bin_s - 0.5
        k = np.floor(position)
        frac = position - k
        below = self.seasonal[k.astype(np.int64) % n]
        above = self.seasonal[(k.astype(np.int64) + 1) % n]
        out: Floats = below + (above - below) * frac
        return out

    def expected(self, t: Floats) -> Floats:
        return self.level + self.seasonal_at(t)

    def season_position(self, t: Floats) -> Floats:
        """Where ``t`` sits in the daily cycle, scaled to about ``[-1, 1]``."""
        return self.seasonal_at(t) / (self.amplitude + self.scale)


def bin_size(interval_s: float) -> float:
    """15-minute bins, or the sampling interval when it is coarser and divides a day."""
    if interval_s <= BIN_S:
        return BIN_S
    rounded = float(round(interval_s))
    return rounded if DAY_S % rounded == 0 and DAY_S / rounded >= 4 else DAY_S / 24


def trimmed_bin_means(index: NDArray[np.int64], x: Floats, nbins: int) -> Floats:
    """Mean of each bin without its lowest and highest samples (NaN for an empty bin).

    The trim is by rank within the bin, so how far off a sample is does not matter. Bins of
    three (5-minute means, as the detector reads its older history) become their median.
    """
    counts = np.bincount(index, minlength=nbins)
    cut = np.where(
        counts >= MIN_TRIMMED, np.maximum(1, np.floor(TRIM_SHARE * counts).astype(np.int64)), 0
    )
    order = np.lexsort((x, index))
    bins = index[order]
    rank = np.arange(bins.shape[0]) - (np.cumsum(counts) - counts)[bins]
    kept = (rank >= cut[bins]) & (rank < (counts - cut)[bins])
    sums = np.bincount(bins[kept], weights=x[order][kept], minlength=nbins)
    means = np.full(nbins, np.nan)
    have = counts > 0
    means[have] = sums[have] / (counts - 2 * cut)[have]
    return means


def fit_baseline(
    t: Floats,
    x: Floats,
    at: float,
    *,
    floor: float,
    bin_s: float = BIN_S,
    history_s: float = HISTORY_S,
    min_history_s: float = MIN_HISTORY_S,
) -> Baseline | None:
    """Fit on the points strictly before ``at``; ``None`` without enough history."""
    lo = int(np.searchsorted(t, at - history_s, side="left"))
    hi = int(np.searchsorted(t, at, side="left"))
    # One bin of slack: rate series start one poll after the first counter read.
    if hi - lo < 2 or at - t[lo] < min_history_s - bin_s:
        return None
    ts, xs = t[lo:hi], x[lo:hi]
    period = round(DAY_S / bin_s)
    first_bin = math.floor(ts[0] / bin_s)
    nbins = math.ceil(at / bin_s) - first_bin
    index = np.floor(ts / bin_s).astype(np.int64) - first_bin
    means = trimmed_bin_means(index, xs, nbins)
    have = np.isfinite(means)
    if nbins < 2 * period - 1 or have.mean() < MIN_COVERAGE:
        return None
    positions = np.arange(nbins)
    filled = np.interp(positions, positions[have], means[have])
    result = STL(filled, period=period, robust=True).fit()
    trend = np.asarray(result.trend, dtype=np.float64)
    component = np.asarray(result.seasonal, dtype=np.float64)
    last = np.arange(nbins - period, nbins)
    seasonal = np.zeros(period)
    seasonal[(first_bin + last) % period] = component[last]
    level = float(trend[-1])
    baseline = Baseline(at, level, seasonal, bin_s, scale=1.0)
    recent = ts >= at - SCALE_WINDOW_S
    residual = xs[recent] - baseline.expected(ts[recent])
    mad = float(np.median(np.abs(residual - np.median(residual)))) * MAD_TO_STD
    return replace(baseline, scale=max(mad, floor, RELATIVE_FLOOR * abs(level)))


def midnights(start: float, end: float) -> list[float]:
    """UTC midnights in ``[start, end)``: the offline refit schedule."""
    first = math.ceil(start / DAY_S) * DAY_S
    return [float(v) for v in np.arange(first, end, DAY_S)]
