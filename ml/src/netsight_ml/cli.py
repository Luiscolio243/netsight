"""``netsight-ml``: train the detectors, evaluate them, fetch NAB.

* ``train``: fit on the train split, choose thresholds on validation, save the bundle
  (used by the backend image build).
* ``evaluate``: train (or load ``--bundle``), score the test split once, run NAB,
  measure online inference latency, write ``results.json``, the figures and the
  results block of ``docs/evaluation.md``.
* ``nab-download``: fetch and verify the NAB files.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import structlog

from netsight_ml import nab, report
from netsight_ml.datasets import SPLITS, SplitSpec, device_dataset
from netsight_ml.families import scale_floor
from netsight_ml.features import baseline_track
from netsight_ml.models import MODELS, Bundle
from netsight_ml.online import OnlineScorer
from netsight_ml.pipeline import (
    GAP_S,
    TOLERANCE_S,
    SplitRun,
    Tuning,
    detections,
    run_split,
    score_split,
    split_refits,
    train,
)

log = structlog.stdlib.get_logger(__name__)


def _days(spec: SplitSpec) -> float:
    return (spec.end_s - spec.scored_start_s) / 86_400.0


def _split_scores(run: SplitRun, bundle: Bundle) -> dict[str, Any]:
    models = {}
    for model in MODELS:
        score = score_split(run.spec, run.scored, run.faults, model, bundle.thresholds[model])
        models[model] = report.score_dict(score, devices=run.spec.devices, days=_days(run.spec))
        models[model]["delays_s"] = [round(d, 1) for d in score.delays_s]
    return {
        "events": next(iter(models.values()))["events"],
        "devices": run.spec.devices,
        "days": _days(run.spec),
        "seconds": round(run.seconds, 1),
        "models": models,
    }


def bench_inference(bundle: Bundle, spec: SplitSpec, polls: int = 400) -> dict[str, Any]:
    """Replay the SNMP polls of one device through ``OnlineScorer`` (single thread)."""
    _, series, _ = device_dataset(spec, 0)
    snmp = [s for s in series if s.interval_s == 15.0]
    scorer = OnlineScorer(bundle)
    refit = split_refits(spec)[0]
    start = int(np.searchsorted(snmp[0].t, refit))
    for s in snmp:
        track = baseline_track(
            s.t, s.x, [refit], floor=scale_floor(s.key.metric), interval_s=s.interval_s
        )
        scorer.set_baseline(s.key, track.baselines[0])
        scorer.warm(s.key, s.t[:start].tolist(), s.x[:start].tolist())
    times = []
    for i in range(start, min(start + polls, snmp[0].t.shape[0])):
        at = float(snmp[0].t[i])
        samples = [(s.key, float(s.x[i])) for s in snmp if i < s.t.shape[0]]
        result = scorer.score(at, samples)
        if result.scored:
            times.append(result.seconds * 1000.0)
    return {
        "series_per_batch": len(snmp),
        "batches": len(times),
        "p50_ms": round(float(np.percentile(times, 50)), 2),
        "p95_ms": round(float(np.percentile(times, 95)), 2),
    }


def _figures(
    out: Path, tunings: dict[str, Tuning], bundle: Bundle, results: dict[str, Any],
    test: SplitRun,
) -> None:  # fmt: skip
    report.plot_threshold_curves(
        {m: (t.thresholds, t.f1) for m, t in tunings.items()},
        bundle.thresholds,
        out / "threshold-curves.png",
    )
    report.plot_recall_by_kind(results["test"], out / "recall-by-kind.png")
    report.plot_delays(
        {m: results["test"]["models"][m]["delays_s"] for m in MODELS}, out / "delays.png"
    )
    _example(out, bundle, test)


def _example(out: Path, bundle: Bundle, test: SplitRun) -> None:
    """One detected test degradation, drawn against its baseline."""
    found = {
        d.device: d
        for d in detections(test.scored, "iforest", bundle.thresholds["iforest"])
        if d.metric == "cpu_pct"
    }
    for fault in sorted(test.faults, key=lambda f: f.start):
        if fault.kind.value != "degradation" or fault.start < test.spec.scored_start_s:
            continue
        index = int(fault.device.rsplit("-", 1)[1]) - 1
        _, series, _ = device_dataset(test.spec, _device_index(test.spec, fault.device, index))
        cpu = next(s for s in series if s.key.metric == "cpu_pct")
        refits = split_refits(test.spec)
        track = baseline_track(cpu.t, cpu.x, refits, floor=scale_floor("cpu_pct"), interval_s=15)
        lo = fault.start - 1800
        hi = fault.end + 1800
        keep = (cpu.t >= lo) & (cpu.t <= hi)
        det = found.get(fault.device)
        opened = det.opened_at if det and fault.start <= det.opened_at <= fault.end + 300 else None
        report.plot_example(
            cpu.t[keep],
            cpu.x[keep],
            expected=track.expected[keep],
            fault=(fault.start, fault.end),
            opened=opened,
            title=f"Test fault: degradation on {fault.device} (magnitude {fault.magnitude:.2f})",
            unit="CPU (%)",
            path=out / "example-degradation.png",
        )
        return


def _device_index(spec: SplitSpec, name: str, guess: int) -> int:
    from netsight_ml.datasets import fleet_and_faults  # noqa: PLC0415

    fleet, _ = fleet_and_faults(spec)
    return next((i for i, d in enumerate(fleet) if d.name == name), guess)


def _nab(cache: Path, bundle: Bundle) -> dict[str, Any]:
    nab.download(cache)
    runs = [nab.run_series(series, bundle) for series in nab.load(cache)]
    result = nab.evaluate(runs)
    return {
        "commit": nab.COMMIT,
        "series": result.series,
        "windows": result.windows,
        "windows_scored": result.windows_scored,
        "labels": nab.NAB_LABELS,
        "models": {
            m: report.score_dict(s, devices=result.series, days=1.0)
            for m, s in result.scores.items()
        },
    }


def cmd_train(args: argparse.Namespace) -> int:
    bundle, _, _ = train(SPLITS["train"], SPLITS["validation"], n_jobs=args.jobs)
    path = bundle.save(args.out)
    log.info("bundle_saved", path=str(path), thresholds=bundle.thresholds,
             validation_f1=bundle.card["validation_f1"])  # fmt: skip
    return 0


def cmd_evaluate(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    bundle, tunings, validation = train(SPLITS["train"], SPLITS["validation"], n_jobs=args.jobs)
    test = run_split(SPLITS["test"], bundle, n_jobs=args.jobs)
    results: dict[str, Any] = {
        "generated": datetime.now(UTC).strftime("%Y-%m-%d"),
        "protocol": {"tolerance_s": TOLERANCE_S, "gap_s": GAP_S},
        "thresholds": bundle.thresholds,
        "model_card": bundle.card,
        "validation": {
            "f1": {m: round(t.best[1], 4) for m, t in tunings.items()},
            "curves": {m: [t.thresholds, [round(f, 4) for f in t.f1]] for m, t in tunings.items()},
        },
        "test": _split_scores(test, bundle),
    }
    if not args.skip_nab:
        results["nab"] = _nab(args.nab_cache, bundle)
    results["inference"] = bench_inference(bundle, SPLITS["test"])
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(
        json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    _figures(args.out, tunings, bundle, results, test)
    report.update_document(args.doc, report.markdown(results))
    log.info("evaluation_done", seconds=round(time.perf_counter() - started, 1),
             test_f1={m: results["test"]["models"][m]["f1"] for m in MODELS})  # fmt: skip
    del validation
    return 0


def cmd_nab_download(args: argparse.Namespace) -> int:
    nab.download(args.nab_cache)
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
    parser = argparse.ArgumentParser(prog="netsight-ml", description=__doc__.split("\n")[0])
    parser.add_argument("--jobs", type=int, default=-1, help="worker processes (-1: all CPUs)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("train", help="train and save the model bundle")
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(run=cmd_train)
    p = sub.add_parser("evaluate", help="full evaluation (synthetic test set, NAB, latency)")
    p.add_argument("--out", type=Path, default=Path("docs/evaluation"))
    p.add_argument("--doc", type=Path, default=Path("docs/evaluation.md"))
    p.add_argument("--nab-cache", type=Path, default=Path("ml/.cache/nab"))
    p.add_argument("--skip-nab", action="store_true")
    p.set_defaults(run=cmd_evaluate)
    p = sub.add_parser("nab-download", help="fetch and verify the NAB data")
    p.add_argument("--nab-cache", type=Path, default=Path("ml/.cache/nab"))
    p.set_defaults(run=cmd_nab_download)
    args = parser.parse_args(argv)
    status: int = args.run(args)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
