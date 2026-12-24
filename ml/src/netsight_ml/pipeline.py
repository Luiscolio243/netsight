"""Train, tune and evaluate the detectors on the synthetic splits.

Work is split by device: each worker process regenerates one device of a split (the
generator is deterministic) and returns only what the parent needs, so no large arrays
cross process boundaries. ``n_jobs=1`` runs everything in-process (tests, coverage).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import structlog
from joblib import Parallel, delayed
from numpy.typing import NDArray

from netsight_common.synth import Fault
from netsight_common.synth.noise import hash64, stable_id
from netsight_ml.alarms import episodes
from netsight_ml.baseline import midnights
from netsight_ml.datasets import Series, SeriesKey, SplitSpec, device_dataset
from netsight_ml.evaluation import Detection, Event, EventScore, score_events
from netsight_ml.families import (
    DEVICE_FAMILIES,
    FAMILY_OF,
    POOLED_INTO_GENERIC,
    Family,
    scale_floor,
)
from netsight_ml.features import FEATURE_NAMES, Z_ROLL, baseline_track, batch_features
from netsight_ml.models import (
    MODELS,
    Bundle,
    Calibrator,
    base_card,
    fit_forest,
    forest_scores,
)
from netsight_ml.synth_np import Floats

log = structlog.stdlib.get_logger(__name__)

TOLERANCE_S = 300.0
GAP_S = 300.0
CALIBRATION_ROWS = 20_000
"""Random scored samples per training series used to calibrate scores."""
FOREST_ROWS = 2_000
"""Of those, how many per series feed the forest of its family."""
THRESHOLD_STEP = 0.1
GENERIC = Family.GENERIC.value
"""Calibration key of the pooled model used on series of unknown kind (NAB)."""
FOREST_SCOPE: Literal["family", "shared"] = "shared"
"""One forest per metric family, or one forest shared by every family (chosen on the
validation set, docs/evaluation.md)."""
CLEAN_MARGIN_S = 600.0
"""Training skips labelled faults and this long after each (feature windows refill)."""


@dataclass(slots=True)
class Prepared:
    key: SeriesKey
    family: Family
    t: Floats
    features: NDArray[np.float64]
    zscore: Floats


def prepare(series: Series, refits: Sequence[float]) -> Prepared:
    """Baseline track, features and z-score of the scored samples of one series."""
    floor = scale_floor(series.key.metric)
    track = baseline_track(series.t, series.x, refits, floor=floor, interval_s=series.interval_s)
    features, valid = batch_features(series.x, track, floor)
    zscore = np.abs(features[:, Z_ROLL])
    return Prepared(
        key=series.key,
        family=FAMILY_OF[series.key.metric],
        t=series.t[valid],
        features=features[valid],
        zscore=zscore[valid],
    )


def raw_scores(
    prepared: Prepared, forests: dict[Family, Any], family: Family | None = None
) -> dict[str, Floats]:
    family = family or prepared.family
    return {
        "zscore": prepared.zscore,
        "stl": np.abs(prepared.features[:, 0]),
        "iforest": forest_scores(forests[family], family, prepared.features),
    }


def split_refits(spec: SplitSpec) -> list[float]:
    return midnights(spec.scored_start_s, spec.end_s)


# ----------------------------------------------------------------------------- workers
@dataclass(slots=True)
class TrainingSample:
    """What one training series contributes: unlabelled rows for its family's forest, and
    normal rows (outside labelled faults) for the calibration of its metric."""

    metric: str
    family: Family
    forest_rows: NDArray[np.float64]
    normal_rows: NDArray[np.float64]
    normal_zscore: Floats


def normal_mask(t: Floats, faults: Iterable[Fault]) -> NDArray[np.bool_]:
    """Samples outside every labelled fault of the device and ``CLEAN_MARGIN_S`` after it."""
    keep = np.ones(t.shape[0], dtype=np.bool_)
    for f in faults:
        keep[(t >= f.start) & (t < f.end + CLEAN_MARGIN_S)] = False
    return keep


def _pick(rng: np.random.Generator, candidates: NDArray[np.int64], size: int) -> NDArray[np.int64]:
    return np.sort(rng.choice(candidates, size=min(size, candidates.size), replace=False))


def _training_samples(spec: SplitSpec, index: int, seed: int) -> list[TrainingSample]:
    _, series, faults = device_dataset(spec, index)
    refits = split_refits(spec)
    out = []
    for s in series:
        p = prepare(s, refits)
        rng = np.random.default_rng(hash64(seed, stable_id(p.key.label())) & 0xFFFF_FFFF)
        every = np.arange(p.t.shape[0])
        normal = np.flatnonzero(normal_mask(p.t, faults))
        forest = _pick(rng, every, FOREST_ROWS)
        calibration = _pick(rng, normal, CALIBRATION_ROWS)
        out.append(
            TrainingSample(
                metric=p.key.metric,
                family=p.family,
                forest_rows=p.features[forest],
                normal_rows=p.features[calibration],
                normal_zscore=p.zscore[calibration],
            )
        )
    return out


@dataclass(slots=True)
class Scored:
    key: SeriesKey
    family: Family
    t: Floats
    rarity: dict[str, NDArray[np.float32]]


def _score_device(spec: SplitSpec, index: int, bundle: Bundle) -> tuple[list[Scored], list[Fault]]:
    _, series, faults = device_dataset(spec, index)
    refits = split_refits(spec)
    out = []
    for s in series:
        p = prepare(s, refits)
        raws = raw_scores(p, bundle.forests)
        rarity = {m: bundle.rarity(m, p.key.metric, raws[m]).astype(np.float32) for m in MODELS}
        out.append(Scored(p.key, p.family, p.t, rarity))
    return out, faults


def _parallel[T](n_jobs: int, tasks: Iterable[Callable[[], T]]) -> list[T]:
    if n_jobs == 1:
        return [task() for task in tasks]
    calls = [delayed(task)() for task in tasks]
    results: list[T] = Parallel(n_jobs=n_jobs, backend="loky")(calls)
    return results


# ----------------------------------------------------------------------------- detections
def detections(scored: Sequence[Scored], model: str, threshold: float) -> list[Detection]:
    out = []
    for s in scored:
        rarity = s.rarity[model]
        for ep in episodes(rarity > threshold):
            end = ep.closed if ep.closed is not None else rarity.shape[0]
            out.append(
                Detection(
                    device=s.key.device,
                    interface=s.key.interface,
                    metric=s.key.metric,
                    opened_at=float(s.t[ep.opened]),
                    closed_at=float(s.t[ep.closed]) if ep.closed is not None else None,
                    peak=float(rarity[ep.opened : end + 1].max()),
                )
            )
    return out


def fault_events(faults: Iterable[Fault]) -> list[Event]:
    return [
        Event(id=f.id, device=f.device, kind=f.kind.value, start=f.start, end=f.end,
              affects=f.affects)
        for f in faults
    ]  # fmt: skip


def score_split(
    spec: SplitSpec, scored: Sequence[Scored], faults: Sequence[Fault], model: str, threshold: float
) -> EventScore:
    return score_events(
        detections(scored, model, threshold),
        fault_events(faults),
        scored_start=spec.scored_start_s,
        scored_end=spec.end_s,
        tolerance_s=TOLERANCE_S,
        gap_s=GAP_S,
    )


@dataclass(slots=True)
class SplitRun:
    spec: SplitSpec
    scored: list[Scored]
    faults: list[Fault]
    seconds: float


def run_split(spec: SplitSpec, bundle: Bundle, *, n_jobs: int) -> SplitRun:
    started = time.perf_counter()
    parts = _parallel(
        n_jobs, [lambda i=i: _score_device(spec, i, bundle) for i in range(spec.devices)]
    )
    scored = [s for part, _ in parts for s in part]
    faults = [f for _, part in parts for f in part]
    return SplitRun(spec, scored, faults, time.perf_counter() - started)


# ----------------------------------------------------------------------------- training
@dataclass(slots=True)
class Tuning:
    """F1 on the validation split for every candidate threshold of one detector."""

    thresholds: list[float] = field(default_factory=list)
    f1: list[float] = field(default_factory=list)

    @property
    def best(self) -> tuple[float, float]:
        """Highest F1; among equal F1, the highest threshold (fewest alarms)."""
        best = max(range(len(self.f1)), key=lambda i: (round(self.f1[i], 6), self.thresholds[i]))
        return self.thresholds[best], self.f1[best]


Calibrators = dict[str, dict[str, Calibrator]]


def _calibrate(
    calibrators: Calibrators,
    key: str,
    family: Family,
    *,
    forest: Any,
    rows: NDArray[np.float64],
    zscore: Floats,
) -> None:
    calibrators["zscore"][key] = Calibrator.fit(zscore)
    calibrators["stl"][key] = Calibrator.fit(np.abs(rows[:, 0]))
    calibrators["iforest"][key] = Calibrator.fit(forest_scores(forest, family, rows))


def _fit_models(
    samples: Sequence[TrainingSample], seed: int
) -> tuple[dict[Family, Any], Calibrators]:
    """One forest per family (unlabelled rows), one calibration per metric (normal rows),
    and the pooled ``generic`` forest and calibration used on unknown series (NAB)."""
    forests: dict[Family, Any] = {}
    calibrators: Calibrators = {m: {} for m in MODELS}
    if FOREST_SCOPE == "shared":
        step = max(1, len(DEVICE_FAMILIES))
        shared = fit_forest(np.concatenate([s.forest_rows[::step] for s in samples]), seed)
        forests = dict.fromkeys([*DEVICE_FAMILIES, Family.GENERIC], shared)
    for family in DEVICE_FAMILIES if FOREST_SCOPE == "family" else ():
        group = [s for s in samples if s.family is family]
        if group:
            forests[family] = fit_forest(np.concatenate([s.forest_rows for s in group]), seed)
    for metric in sorted({s.metric for s in samples}):
        group = [s for s in samples if s.metric == metric]
        family = group[0].family
        rows = np.concatenate([s.normal_rows for s in group])
        zscore = np.concatenate([s.normal_zscore for s in group])
        _calibrate(calibrators, metric, family, forest=forests[family], rows=rows, zscore=zscore)
    pooled = [s for s in samples if s.family in POOLED_INTO_GENERIC]
    if pooled:
        half, share = FOREST_ROWS // 2, CALIBRATION_ROWS // 4
        if Family.GENERIC not in forests:
            forests[Family.GENERIC] = fit_forest(
                np.concatenate([s.forest_rows[::2][:half] for s in pooled]), seed
            )
        rows = np.concatenate([s.normal_rows[::4][:share] for s in pooled])
        zscore = np.concatenate([s.normal_zscore[::4][:share] for s in pooled])
        _calibrate(
            calibrators,
            GENERIC,
            Family.GENERIC,
            forest=forests[Family.GENERIC],
            rows=rows,
            zscore=zscore,
        )
    return forests, calibrators


def tune(run: SplitRun, bundle: Bundle) -> dict[str, Tuning]:
    top = max(c.max_rarity for per in bundle.calibrators.values() for c in per.values())
    grid = [round(float(v), 3) for v in np.arange(0.5, top + 1e-9, THRESHOLD_STEP)]
    out = {}
    for model in MODELS:
        tuning = Tuning()
        for threshold in grid:
            result = score_split(run.spec, run.scored, run.faults, model, threshold)
            tuning.thresholds.append(threshold)
            tuning.f1.append(result.f1)
        out[model] = tuning
    return out


def train(
    train_spec: SplitSpec, validation_spec: SplitSpec, *, seed: int = 7, n_jobs: int = -1
) -> tuple[Bundle, dict[str, Tuning], SplitRun]:
    """Fit forests and calibrators on ``train_spec``, pick thresholds on ``validation_spec``."""
    started = time.perf_counter()
    parts = _parallel(
        n_jobs,
        [lambda i=i: _training_samples(train_spec, i, seed) for i in range(train_spec.devices)],
    )
    samples = [s for part in parts for s in part]
    forests, calibrators = _fit_models(samples, seed)
    log.info("models_fitted", seconds=round(time.perf_counter() - started, 1))
    bundle = Bundle(forests=forests, calibrators=calibrators, thresholds={})
    validation = run_split(validation_spec, bundle, n_jobs=n_jobs)
    tunings = tune(validation, bundle)
    for model, tuning in tunings.items():
        bundle.thresholds[model] = tuning.best[0]
    bundle.card = {
        **base_card(),
        "features": list(FEATURE_NAMES),
        "families": {m: f.value for m, f in FAMILY_OF.items()},
        "splits": {s.name: _split_card(s) for s in (train_spec, validation_spec)},
        "seed": seed,
        "thresholds": bundle.thresholds,
        "validation_f1": {m: round(t.best[1], 4) for m, t in tunings.items()},
        "training_seconds": round(time.perf_counter() - started, 1),
    }
    return bundle, tunings, validation


def _split_card(spec: SplitSpec) -> dict[str, Any]:
    p = spec.params
    return {
        "fault_seed": spec.fault_seed,
        "fleet_seed": spec.fleet_seed,
        "devices": spec.devices,
        "start": spec.start.isoformat(),
        "warmup_days": spec.warmup_days,
        "days": spec.days,
        "faults_per_device_per_day": p.per_device_per_day,
        "magnitude": list(p.magnitude),
        "start_hours": list(p.start_hours),
        "durations_s": {k.value: list(v) for k, v in p.durations_s.items()},
    }
