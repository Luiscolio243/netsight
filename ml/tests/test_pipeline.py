"""Training, tuning, evaluation, NAB and the CLI on tiny splits (one device, one day)."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from netsight_ml import cli, nab, report
from netsight_ml.datasets import SPLITS, SplitSpec
from netsight_ml.families import DEVICE_FAMILIES, Family
from netsight_ml.models import MODELS, Bundle
from netsight_ml.pipeline import (
    SplitRun,
    Tuning,
    _parallel,
    detections,
    fault_events,
    normal_mask,
    run_split,
    score_split,
    train,
)

TINY: dict[str, SplitSpec] = {
    name: dataclasses.replace(spec, devices=1, days=1) for name, spec in SPLITS.items()
}


@pytest.fixture(scope="module")
def trained() -> tuple[Bundle, dict[str, Tuning], SplitRun]:
    return train(TINY["train"], TINY["validation"], n_jobs=1)


@pytest.fixture(scope="module")
def test_run(trained: tuple[Bundle, dict[str, Tuning], SplitRun]) -> SplitRun:
    return run_split(TINY["test"], trained[0], n_jobs=1)


def test_training_builds_a_complete_bundle(
    trained: tuple[Bundle, dict[str, Tuning], SplitRun], tmp_path: Path
) -> None:
    bundle, tunings, validation = trained
    assert set(bundle.thresholds) == set(MODELS)
    assert len({id(bundle.forests[f]) for f in (*DEVICE_FAMILIES, Family.GENERIC)}) == 1
    for model in MODELS:
        assert "generic" in bundle.calibrators[model]
        assert "cpu_pct" in bundle.calibrators[model]
        assert tunings[model].thresholds == sorted(tunings[model].thresholds)
        assert bundle.thresholds[model] == tunings[model].best[0]
    assert bundle.card["splits"]["train"]["fault_seed"] == 1001
    assert bundle.card["features"][-1] == "season"
    assert len(validation.scored) == 25
    path = bundle.save(tmp_path / "model")
    assert json.loads((tmp_path / "model" / "model-card.json").read_text())["format"] == 1
    assert Bundle.load(path).thresholds == bundle.thresholds


def test_scoring_a_split(
    trained: tuple[Bundle, dict[str, Tuning], SplitRun], test_run: SplitRun
) -> None:
    bundle = trained[0]
    spec = test_run.spec
    events = [f for f in test_run.faults if spec.scored_start_s <= f.start < spec.end_s]
    for model in MODELS:
        result = score_split(spec, test_run.scored, test_run.faults, model, 0.5)
        assert result.events == len(events)
        assert result.detected + result.false_positive_events > 0  # a low threshold alarms
        strict = score_split(spec, test_run.scored, test_run.faults, model, 99.0)
        assert strict.detected == strict.false_positive_events == 0
    found = detections(test_run.scored, "iforest", bundle.thresholds["iforest"])
    assert all(d.closed_at is None or d.closed_at >= d.opened_at for d in found)
    assert [e.id for e in fault_events(test_run.faults)] == [f.id for f in test_run.faults]


def test_normal_mask_skips_faults_and_their_tail() -> None:
    fault = TINY["train"]
    t = np.arange(0.0, 3000.0, 100.0)
    fake = dataclasses.make_dataclass("F", [("start", float), ("end", float)])
    mask = normal_mask(t, [fake(1000.0, 1200.0)])  # type: ignore[list-item]
    assert not mask[(t >= 1000) & (t < 1800)].any()
    assert mask[(t < 1000) | (t >= 1800)].all()
    assert fault.devices == 1


def test_parallel_runs_tasks_in_worker_processes() -> None:
    assert _parallel(2, [lambda: 1, lambda: 2]) == [1, 2]


def test_inference_benchmark(trained: tuple[Bundle, dict[str, Tuning], SplitRun]) -> None:
    result = cli.bench_inference(trained[0], TINY["test"], polls=20)
    assert result["batches"] == 20
    assert result["series_per_batch"] == 22
    assert 0 < result["p50_ms"] <= result["p95_ms"]


# ----------------------------------------------------------------------------- NAB
def _write_nab(cache: Path) -> dict[str, Any]:
    """Two NAB-shaped series: 9 days at 5 minutes, one labelled spike on day 7."""
    rng = np.random.default_rng(0)
    start = datetime(2015, 1, 1, tzinfo=UTC).timestamp()
    files: dict[str, str] = {}
    windows: dict[str, list[list[str]]] = {}
    for name in ("realX/a.csv", "realX/b.csv"):
        t = start + 300.0 * np.arange(9 * 288)
        x = 50 + 10 * np.sin(2 * np.pi * t / 86400) + rng.normal(0, 1, t.size)
        spike = int(7.5 * 288)
        x[spike : spike + 12] += 80
        lines = ["timestamp,value"] + [
            f"{datetime.fromtimestamp(ti, UTC):%Y-%m-%d %H:%M:%S},{xi:.3f}"
            for ti, xi in zip(t, x, strict=True)
        ]
        path = cache / "data" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        body = ("\n".join(lines) + "\n").encode()
        path.write_bytes(body)
        files[f"data/{name}"] = hashlib.sha256(body).hexdigest()
        stamp = [datetime.fromtimestamp(t[i], UTC).strftime("%Y-%m-%d %H:%M:%S.%f") for i in
                 (spike - 6, spike + 18)]  # fmt: skip
        windows[name] = [stamp]
    labels = cache / nab.WINDOWS_FILE
    labels.parent.mkdir(parents=True, exist_ok=True)
    labels.write_text(json.dumps(windows), encoding="utf-8")
    files[nab.WINDOWS_FILE] = hashlib.sha256(labels.read_bytes()).hexdigest()
    return {"commit": nab.COMMIT, "files": files}


def test_nab_download_verifies_every_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source"
    manifest = _write_nab(source)
    fetched: list[str] = []

    def fake_fetch(url: str, timeout_s: float = 60.0) -> bytes:
        fetched.append(url)
        return (source / url.removeprefix(nab.RAW_URL)).read_bytes()

    monkeypatch.setattr(nab, "_fetch", fake_fetch)
    cache = tmp_path / "cache"
    assert nab.download(cache, manifest) == 3
    assert nab.download(cache, manifest) == 0  # cached and verified
    (cache / "data/realX/a.csv").write_text("tampered", encoding="utf-8")
    assert nab.download(cache, manifest) == 1
    bad = {**manifest, "files": {**manifest["files"], "data/realX/a.csv": "0" * 64}}
    (cache / "data/realX/a.csv").unlink()
    with pytest.raises(ValueError, match="SHA-256"):
        nab.download(cache, bad)
    assert all(u.startswith(nab.RAW_URL) for u in fetched)


def test_nab_fetch_refuses_plain_http() -> None:
    with pytest.raises(ValueError, match="https"):
        nab._fetch("http://example.com/x")


def test_the_committed_manifest_matches_the_pinned_commit() -> None:
    manifest = nab.load_manifest()
    assert len([p for p in manifest["files"] if p.endswith(".csv")]) == 58
    assert nab.WINDOWS_FILE in manifest["files"]


def test_nab_evaluation(
    trained: tuple[Bundle, dict[str, Tuning], SplitRun], tmp_path: Path
) -> None:
    _write_nab(tmp_path)
    series = nab.load(tmp_path)
    assert [s.name for s in series] == ["realX/a.csv", "realX/b.csv"]
    assert series[0].interval_s == 300.0
    assert series[0].probation == min(int(0.15 * series[0].t.size), 750)
    runs = [nab.run_series(s, trained[0]) for s in series]
    result = nab.evaluate(runs)
    assert (result.series, result.windows, result.windows_scored) == (2, 2, 2)
    local = result.scores[nab.LOCAL_MODEL]
    assert local.detected == 2  # an 80-sigma spike, after a quiet learning period
    assert set(result.scores) == set(nab.NAB_MODELS)


# ----------------------------------------------------------------------------- CLI + report
def test_cli_evaluate_writes_results_figures_and_the_document(
    trained: tuple[Bundle, dict[str, Tuning], SplitRun],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "SPLITS", TINY)
    monkeypatch.setattr(cli, "train", lambda *_args, **_kwargs: trained)
    _write_nab(tmp_path / "nab")
    monkeypatch.setattr(nab, "download", lambda *_args, **_kwargs: 0)
    doc = tmp_path / "evaluation.md"
    doc.write_text(f"# x\n\n{report.START}\nPLACEHOLDER\n{report.END}\n", encoding="utf-8")
    out = tmp_path / "out"
    args = ["--jobs", "1", "evaluate", "--out", str(out), "--doc", str(doc)]
    assert cli.main([*args, "--nab-cache", str(tmp_path / "nab")]) == 0
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert set(results["test"]["models"]) == set(MODELS)
    assert results["nab"]["windows"] == 2
    assert {"threshold-curves.png", "recall-by-kind.png", "delays.png"} <= {
        p.name for p in out.iterdir()
    }
    text = doc.read_text(encoding="utf-8")
    assert "PLACEHOLDER" not in text
    assert "| Isolation Forest |" in text
    assert "### NAB (externo)" in text
    assert "### Latencia de inferencia" in text
    assert cli.main(["--jobs", "1", "train", "--out", str(tmp_path / "model")]) == 0
    assert (tmp_path / "model" / "bundle.joblib").exists()
    assert cli.main(["nab-download", "--nab-cache", str(tmp_path / "nab")]) == 0


def test_update_document_needs_the_markers(tmp_path: Path) -> None:
    doc = tmp_path / "doc.md"
    doc.write_text("no markers\n", encoding="utf-8")
    with pytest.raises(ValueError, match="results:start"):
        report.update_document(doc, "x")
