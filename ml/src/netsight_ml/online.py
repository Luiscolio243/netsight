"""Online scoring: the same features, forest and hysteresis as the offline evaluation,
fed one poll at a time. I/O (streams, database, warm-up) lives in the backend worker.

A series is **cold** until it has a baseline (two days of history, refitted daily by
the caller) and a full feature window (241 samples: the rolling z-score looks back one
hour at 15 s); cold series are not scored. ``warm`` fills the window from history.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from netsight_ml.alarms import Hysteresis
from netsight_ml.baseline import Baseline
from netsight_ml.datasets import SeriesKey
from netsight_ml.families import FAMILY_OF, Family, scale_floor
from netsight_ml.features import N_FEATURES, Z_ROLL, StreamingFeatures
from netsight_ml.models import Bundle, forest_scores

ONLINE_MODELS = ("iforest", "stl", "zscore")


@dataclass(slots=True)
class SeriesState:
    key: SeriesKey
    family: Family
    features: StreamingFeatures
    baseline: Baseline | None = None
    hysteresis: Hysteresis = field(default_factory=Hysteresis)
    opened_at: float | None = None
    peak: float = 0.0
    last_t: float = -np.inf

    @property
    def cold(self) -> bool:
        return self.baseline is None or len(self.features) < self.features.window


@dataclass(frozen=True, slots=True)
class Transition:
    """An anomaly opened or closed on one series."""

    key: SeriesKey
    kind: Literal["open", "close"]
    at: float
    opened_at: float
    value: float
    expected: float
    rarity: float
    peak: float


@dataclass(frozen=True, slots=True)
class PollResult:
    transitions: list[Transition]
    scored: int
    cold: int
    seconds: float
    """Wall time of feature extraction and model scoring for the poll."""


class OnlineScorer:
    def __init__(self, bundle: Bundle, model: str = "iforest") -> None:
        if model not in ONLINE_MODELS:
            msg = f"online scoring supports {ONLINE_MODELS}, not {model!r}"
            raise ValueError(msg)
        self.bundle = bundle
        self.model = model
        self.threshold = bundle.thresholds[model]
        self.series: dict[SeriesKey, SeriesState] = {}

    def state(self, key: SeriesKey) -> SeriesState:
        state = self.series.get(key)
        if state is None:
            state = SeriesState(
                key=key,
                family=FAMILY_OF[key.metric],
                features=StreamingFeatures(scale_floor(key.metric)),
            )
            self.series[key] = state
        return state

    def set_baseline(self, key: SeriesKey, baseline: Baseline) -> None:
        self.state(key).baseline = baseline

    def warm(self, key: SeriesKey, t: Sequence[float], x: Sequence[float]) -> int:
        """Fill the feature window of ``key`` with its latest history, without scoring:
        no anomaly can open on history. Needs the baseline first; returns samples used."""
        state = self.state(key)
        if state.baseline is None:
            return 0
        used = 0
        window = state.features.window
        for ti, xi in zip(t[-window:], x[-window:], strict=True):
            if ti > state.last_t and math.isfinite(xi):
                state.features.push(float(ti), float(xi), state.baseline)
                state.last_t = float(ti)
                used += 1
        return used

    @property
    def cold_series(self) -> int:
        return sum(1 for s in self.series.values() if s.cold)

    def score(self, t: float, samples: Iterable[tuple[SeriesKey, float]]) -> PollResult:
        """Score one poll of a device: ``samples`` are (series, value) measured at ``t``."""
        started = time.perf_counter()
        rows: list[tuple[SeriesState, np.ndarray, float]] = []
        cold = 0
        for key, value in samples:
            if key.metric not in FAMILY_OF:
                continue
            state = self.state(key)
            if t <= state.last_t or state.baseline is None:
                cold += state.baseline is None
                continue
            state.last_t = t
            row = state.features.push(t, value, state.baseline)
            if row is None:
                cold += 1
                continue
            if np.all(np.isfinite(row)):
                rows.append((state, row, value))
        raw = self._raw_scores(rows)
        transitions: list[Transition] = []
        for (state, _, value), r in zip(rows, raw, strict=True):
            rarity = self.bundle.rarity(self.model, state.key.metric, np.array([r]))[0]
            transitions.extend(self._update(state, t, value, float(rarity)))
        return PollResult(transitions, len(rows), cold, time.perf_counter() - started)

    def _raw_scores(self, rows: Sequence[tuple[SeriesState, np.ndarray, float]]) -> np.ndarray:
        if not rows:
            return np.zeros(0)
        matrix = np.vstack([row for _, row, _ in rows]).reshape(-1, N_FEATURES)
        if self.model == "zscore":
            return np.abs(matrix[:, Z_ROLL])
        if self.model == "stl":
            return np.abs(matrix[:, 0])
        # One call per distinct forest: a shared forest scores the whole poll at once
        # (each call costs a few ms of fixed overhead).
        raw = np.zeros(matrix.shape[0])
        by_forest: dict[int, list[int]] = defaultdict(list)
        forests = {}
        for i, (state, _, _) in enumerate(rows):
            forest = self.bundle.forests[state.family]
            by_forest[id(forest)].append(i)
            forests[id(forest)] = forest
        for ident, index in by_forest.items():
            raw[index] = forest_scores(forests[ident], Family.GENERIC, matrix[index])
        return raw

    def _update(
        self, state: SeriesState, t: float, value: float, rarity: float
    ) -> list[Transition]:
        change = state.hysteresis.update(rarity > self.threshold)
        if state.opened_at is not None or change == "open":
            state.peak = max(state.peak, rarity)
        if change is None or state.baseline is None:
            return []
        expected = float(state.baseline.expected(np.array([t]))[0])
        if change == "open":
            state.opened_at = t
        opened_at = state.opened_at if state.opened_at is not None else t
        transition = Transition(
            key=state.key,
            kind=change,
            at=t,
            opened_at=opened_at,
            value=value,
            expected=expected,
            rarity=rarity,
            peak=state.peak,
        )
        if change == "close":
            state.opened_at = None
            state.peak = 0.0
        return [transition]
