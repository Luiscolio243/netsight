"""External evaluation on the Numenta Anomaly Benchmark (NAB).

The data (58 series and the labelled anomaly windows) is downloaded at evaluation time
from one fixed commit of github.com/numenta/NAB (MIT licence) and checked against the
SHA-256 manifest committed next to this file; it is never stored in this repository.

Protocol (docs/evaluation.md):

* Same event-level metric as the synthetic set: a NAB window is detected when an
  anomaly opens inside it (no extra tolerance: NAB windows already add slack around
  each anomaly). False alarms are grouped per series, 20 sampling intervals apart.
* No label is used to fit or tune anything. Detectors start scoring after NAB's
  probationary period (15 % of the series, at most 750 samples) and after they have
  enough history: two days for the STL baseline plus one day (at least 288 samples)
  for the per-series forest. Windows that start earlier are left out, for every
  detector alike; the report says how many remain.
* Rows: the three detectors exactly as trained on the synthetic set (pooled "generic"
  family, thresholds from the synthetic validation set), plus an Isolation Forest
  fitted on each NAB series alone, alarming when a score exceeds every score seen
  while it learned.
"""

from __future__ import annotations

import hashlib
import json
import math
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import numpy as np
import structlog

from netsight_ml.alarms import episodes
from netsight_ml.baseline import DAY_S, midnights
from netsight_ml.evaluation import Detection, Event, EventScore, score_events
from netsight_ml.families import Family
from netsight_ml.features import Z_ROLL, baseline_track, batch_features
from netsight_ml.models import MODELS, Bundle, fit_forest, forest_scores
from netsight_ml.synth_np import Floats

log = structlog.stdlib.get_logger(__name__)

COMMIT = "ea702d75cc2258d9d7dd35ca8e5e2539d71f3140"
RAW_URL = f"https://raw.githubusercontent.com/numenta/NAB/{COMMIT}/"
TREE_URL = f"https://api.github.com/repos/numenta/NAB/git/trees/{COMMIT}?recursive=1"
WINDOWS_FILE = "labels/combined_windows.json"
MANIFEST = "nab_manifest.json"
PROBATION_SHARE = 0.15
PROBATION_CAP = 750
GAP_INTERVALS = 20
LEARN_MIN_SAMPLES = 288
LOCAL_MODEL = "iforest_local"
NAB_MODELS = (*MODELS, LOCAL_MODEL)
NAB_LABELS = {  # shown in docs/evaluation.md (Spanish)
    "zscore": "z-score móvil (calibración sintética)",
    "stl": "Residuo STL (calibración sintética)",
    "iforest": "Isolation Forest (modelo sintético)",
    LOCAL_MODEL: "Isolation Forest (ajustado en cada serie de NAB)",
}


def _fetch(url: str, timeout_s: float = 60.0) -> bytes:
    if not url.startswith("https://"):
        msg = "NAB URLs must be https"
        raise ValueError(msg)
    request = urllib.request.Request(url, headers={"User-Agent": "netsight-ml"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=timeout_s) as response:  # noqa: S310 - https only
        body: bytes = response.read()
        return body


def load_manifest() -> dict[str, Any]:
    text = resources.files("netsight_ml").joinpath(MANIFEST).read_text(encoding="utf-8")
    manifest: dict[str, Any] = json.loads(text)
    if manifest.get("commit") != COMMIT:
        msg = "NAB manifest does not match the pinned commit"
        raise ValueError(msg)
    return manifest


def build_manifest(destination: Path, cache: Path) -> dict[str, Any]:
    """List the data files of the pinned commit, store them in ``cache`` and hash them.
    Run once, review, and commit the manifest; ``download`` then only verifies."""
    tree = json.loads(_fetch(TREE_URL))["tree"]
    paths = sorted(
        e["path"] for e in tree if e["path"].startswith("data/") and e["path"].endswith(".csv")
    )
    files = {}
    for path in [*paths, WINDOWS_FILE]:
        body = _fetch(RAW_URL + path)
        files[path] = hashlib.sha256(body).hexdigest()
        target = cache / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    manifest = {"commit": COMMIT, "source": "https://github.com/numenta/NAB", "files": files}
    destination.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def download(cache: Path, manifest: dict[str, Any] | None = None) -> int:
    """Fetch missing or corrupted files into ``cache``; returns how many were fetched."""
    manifest = manifest or load_manifest()
    fetched = 0
    for path, digest in manifest["files"].items():
        target = cache / path
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
            continue
        body = _fetch(RAW_URL + path)
        if hashlib.sha256(body).hexdigest() != digest:
            msg = f"NAB file {path} does not match its SHA-256"
            raise ValueError(msg)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(target.suffix + ".part")
        partial.write_bytes(body)
        partial.replace(target)
        fetched += 1
    log.info("nab_ready", files=len(manifest["files"]), fetched=fetched, cache=str(cache))
    return fetched


def _epoch(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=UTC).timestamp()


@dataclass(slots=True)
class NabSeries:
    name: str
    t: Floats
    x: Floats
    windows: list[tuple[float, float]]

    @property
    def interval_s(self) -> float:
        return float(np.median(np.diff(self.t)))

    @property
    def probation(self) -> int:
        return min(math.floor(PROBATION_SHARE * self.t.size), PROBATION_CAP)


def load(cache: Path) -> list[NabSeries]:
    windows = json.loads((cache / WINDOWS_FILE).read_text(encoding="utf-8"))
    out = []
    for path in sorted((cache / "data").rglob("*.csv")):
        name = path.relative_to(cache / "data").as_posix()
        rows = path.read_text(encoding="utf-8").splitlines()[1:]
        stamps, values = zip(*(r.split(",")[:2] for r in rows if r.strip()), strict=True)
        t = np.array([_epoch(s) for s in stamps])
        order = np.argsort(t, kind="stable")
        out.append(
            NabSeries(
                name=name,
                t=t[order],
                x=np.array([float(v) for v in values])[order],
                windows=[(_epoch(a), _epoch(b)) for a, b in windows.get(name, [])],
            )
        )
    return out


def _always(_metric: str, _interface: str | None) -> bool:
    return True


@dataclass(slots=True)
class NabSeriesRun:
    name: str
    scoring_start: float
    end: float
    gap_s: float
    events: list[Event]
    detections: dict[str, list[Detection]]


def run_series(series: NabSeries, bundle: Bundle, seed: int = 7) -> NabSeriesRun:
    t, x, interval = series.t, series.x, series.interval_s
    span = float(np.percentile(x, 99) - np.percentile(x, 1)) if x.size else 0.0
    floor = max(1e-9, 0.01 * span)
    refits = midnights(t[0] + 2 * DAY_S - interval, t[-1] + 1)
    track = baseline_track(t, x, refits, floor=floor, interval_s=interval)
    features, valid = batch_features(x, track, floor)
    zscore = np.abs(features[:, Z_ROLL])
    first_fit = track.baselines[0].fitted_at if track.baselines else np.inf
    learn_s = max(DAY_S, LEARN_MIN_SAMPLES * interval)
    start = max(float(t[series.probation]), first_fit + learn_s)
    events = [
        Event(id=f"{series.name}#{i}", device=series.name, kind="nab", start=a, end=b,
              affects=_always)
        for i, (a, b) in enumerate(series.windows)
    ]  # fmt: skip
    learn = valid & (t >= first_fit) & (t < start)
    scored = valid & (t >= start)
    raws: dict[str, Floats] = {
        "zscore": zscore[scored],
        "stl": np.abs(features[scored, 0]),
        "iforest": forest_scores(bundle.forests[Family.GENERIC], Family.GENERIC, features[scored]),
    }
    flags: dict[str, Any] = {
        m: bundle.rarity(m, Family.GENERIC.value, raws[m]) > bundle.thresholds[m] for m in MODELS
    }
    if learn.sum() >= 2:
        forest = fit_forest(features[learn], seed)
        ceiling = float(forest_scores(forest, Family.GENERIC, features[learn]).max())
        flags[LOCAL_MODEL] = forest_scores(forest, Family.GENERIC, features[scored]) > ceiling
    else:
        flags[LOCAL_MODEL] = np.zeros(int(scored.sum()), dtype=bool)
    times = t[scored]
    detections = {
        m: [
            Detection(device=series.name, interface=None, metric="value",
                      opened_at=float(times[ep.opened]))
            for ep in episodes(np.asarray(f, dtype=bool))
        ]
        for m, f in flags.items()
    }  # fmt: skip
    return NabSeriesRun(
        name=series.name,
        scoring_start=start,
        end=float(t[-1]),
        gap_s=GAP_INTERVALS * interval,
        events=events,
        detections=detections,
    )


@dataclass(slots=True)
class NabResult:
    scores: dict[str, EventScore]
    series: int
    windows: int
    windows_scored: int


def evaluate(runs: list[NabSeriesRun]) -> NabResult:
    """Pool the per-series results (each series has its own scored period and gap)."""
    totals: dict[str, list[EventScore]] = {m: [] for m in NAB_MODELS}
    for run in runs:
        for model in NAB_MODELS:
            totals[model].append(
                score_events(
                    run.detections[model],
                    run.events,
                    scored_start=run.scoring_start,
                    scored_end=run.end + 1.0,
                    tolerance_s=0.0,
                    gap_s=run.gap_s,
                )
            )
    scores = {m: _pool(parts) for m, parts in totals.items()}
    windows = sum(len(r.events) for r in runs)
    return NabResult(scores, len(runs), windows, scores[MODELS[0]].events)


def _pool(parts: list[EventScore]) -> EventScore:
    events = sum(p.events for p in parts)
    detected = sum(p.detected for p in parts)
    fp = sum(p.false_positive_events for p in parts)
    precision = detected / (detected + fp) if detected + fp else 0.0
    recall = detected / events if events else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    delays = tuple(sorted(d for p in parts for d in p.delays_s))
    return EventScore(
        events=events,
        detected=detected,
        false_positive_events=fp,
        precision=precision,
        recall=recall,
        f1=f1,
        delays_s=delays,
        recall_by_kind={"nab": (detected, events)},
        detected_ids=frozenset().union(*(p.detected_ids for p in parts)),
    )
