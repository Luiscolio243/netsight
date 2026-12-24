"""The three detectors, the score calibration and the model bundle.

Every detector turns a sample into a raw score (higher = more anomalous):

* ``zscore``: rolling z-score over the previous 240 samples (no seasonality);
* ``stl``: ``|z_now|``, the residual against the STL baseline;
* ``iforest``: Isolation Forest anomaly score (``-score_samples``) on the seven window
  features, one forest per metric family.

Raw scores are not comparable across metrics (a flat link-status series and a noisy
traffic series), so each (detector, metric) pair maps scores to a **rarity**
``-log10(P[score >= s])``, where P is measured on *normal* training samples (outside the
labelled faults). One threshold on rarity per detector, chosen on the validation set,
then applies to every metric: it is the false-alarm rate per sample one accepts.
"""

from __future__ import annotations

import math
import platform
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import sklearn
from numpy.typing import NDArray
from sklearn.ensemble import IsolationForest

from netsight_ml.families import Family
from netsight_ml.synth_np import Floats

MODELS = ("zscore", "stl", "iforest")
MODEL_LABELS = {  # shown in docs/evaluation.md (Spanish)
    "zscore": "z-score móvil",
    "stl": "Residuo STL",
    "iforest": "Isolation Forest",
}
FOREST_TREES = 100
FOREST_SAMPLES = 256
CALIBRATION_LEVELS = 400
BUNDLE_FORMAT = 1
DISCRETE_FAMILIES = frozenset({Family.LINK, Family.ERRORS, Family.LOSS})
"""Families whose feature rows repeat a lot: scored once per distinct row."""


@dataclass(frozen=True, slots=True)
class Calibrator:
    """Monotone map from raw score to rarity, from the training score distribution."""

    scores: Floats
    rarity: Floats

    @classmethod
    def fit(cls, values: Floats) -> Calibrator:
        values = values[np.isfinite(values)]
        if values.size < 2:
            return cls(np.array([0.0, 1.0]), np.array([0.0, 0.0]))
        top = math.log10(values.size)
        rarity = np.linspace(0.0, top, CALIBRATION_LEVELS)
        quantiles = np.quantile(values, 1.0 - 10.0 ** (-rarity))
        quantiles = np.maximum.accumulate(quantiles)
        span = float(quantiles[-1] - quantiles[0]) or 1.0
        # np.interp needs increasing abscissae; ties get a negligible ramp.
        quantiles = quantiles + np.arange(quantiles.size) * span * 1e-12
        return cls(quantiles, rarity)

    @property
    def max_rarity(self) -> float:
        return float(self.rarity[-1])

    def __call__(self, raw: Floats) -> Floats:
        return np.interp(raw, self.scores, self.rarity, left=0.0, right=self.max_rarity)


def forest_scores(forest: IsolationForest, family: Family, rows: NDArray[np.float64]) -> Floats:
    """``-score_samples`` (higher = more anomalous), deduplicating repeated rows."""
    if rows.shape[0] == 0:
        return np.zeros(0)
    if family in DISCRETE_FAMILIES:
        unique, inverse = np.unique(np.round(rows, 9), axis=0, return_inverse=True)
        return -np.asarray(forest.score_samples(unique), dtype=np.float64)[inverse.ravel()]
    return -np.asarray(forest.score_samples(rows), dtype=np.float64)


def fit_forest(rows: NDArray[np.float64], seed: int) -> IsolationForest:
    forest = IsolationForest(
        n_estimators=FOREST_TREES,
        max_samples=min(FOREST_SAMPLES, rows.shape[0]),
        random_state=seed,
    )
    forest.fit(rows)
    return forest


@dataclass(slots=True)
class Bundle:
    """Everything the online detector loads: forests, calibrators and thresholds."""

    forests: dict[Family, IsolationForest]
    calibrators: dict[str, dict[str, Calibrator]]
    """model -> metric name (or ``generic``) -> calibration on normal training data."""
    thresholds: dict[str, float]
    card: dict[str, Any] = field(default_factory=dict)

    def rarity(self, model: str, key: str, raw: Floats) -> Floats:
        return self.calibrators[model][key](raw)

    def save(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "bundle.joblib"
        joblib.dump(self, path, compress=3)
        card = directory / "model-card.json"
        import json  # noqa: PLC0415

        card.write_text(json.dumps(self.card, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path) -> Bundle:
        """Only load bundles you built: joblib files can run code when loaded."""
        bundle = joblib.load(path)
        if not isinstance(bundle, Bundle):
            msg = f"{path} does not hold a model bundle"
            raise TypeError(msg)
        if bundle.card.get("format") != BUNDLE_FORMAT:
            msg = f"{path}: bundle format {bundle.card.get('format')}, expected {BUNDLE_FORMAT}"
            raise ValueError(msg)
        return bundle


def base_card() -> dict[str, Any]:
    return {
        "format": BUNDLE_FORMAT,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "numpy": np.__version__,
        "scikit_learn": sklearn.__version__,
        "forest": {"trees": FOREST_TREES, "max_samples": FOREST_SAMPLES},
    }
