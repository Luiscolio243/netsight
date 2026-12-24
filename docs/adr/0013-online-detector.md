# ADR-0013: Online detector: one trained bundle, per-series state, daily baselines

- **Status:** Accepted
- **Date:** 2026-12-23

## Context

Phase 3 needs the detectors evaluated offline (`docs/evaluation.md`) to run on live data
with the same behaviour, a measured inference latency, and no dependency on the
database for scoring new samples (ADR-0008). Three questions had to be settled: where
the model is trained, how per-series state is built, and how baselines stay current.

## Decision

- **Training at image build.** The backend image has a `model` stage that runs
  `netsight-ml train`: fixed seeds, the train split to fit, the validation split to pick
  thresholds. It writes `bundle.joblib` (forest, rarity calibrations, thresholds) and a
  human-readable `model-card.json`. The stage runs on the build machine's architecture;
  the bundle is plain NumPy/scikit-learn data that loads the same on arm64. No training
  happens at runtime and no model file is committed.
- **Same code offline and online.** `netsight_ml.online` reuses the feature, rarity
  and hysteresis code of the evaluation, one sample at a time; a test checks that it
  opens anomalies on exactly the samples the batch path does.
- **`netsight-detector` worker**: its own consumer group on `metrics.v1`, created at the
  stream tail (it never replays the backlog). Per poll it scores every warm series of
  the device, opens and closes anomalies in the `anomalies` table (`source=detector`,
  idempotent on `source_ref`, Spanish summary) and publishes `anomalies.v1` events with
  the Redis entry time of the triggering sample, for the alert-latency measurement
  (Phase 4).
- **Model choice by configuration** (`NETSIGHT_MODEL`): `zscore`, `iforest` or `stl`;
  all three are in the bundle. The default is the rolling z-score (owner decision,
  2026-12-23). It beat the Isolation Forest, the plan's main model, on the frozen test
  set: F1 0.955 vs 0.870, 12 vs 38 false-alarm events, and every degradation flagged
  while it was happening. The forest stays available and evaluated.
- **Baselines.** At start-up the worker reads three days of history per series from the
  database (5-minute rollups, raw samples for the last day), fits the STL baselines as
  of *now* and fills each feature window (241 samples). A series is fitted only when
  its stored history reaches within 5 minutes of *now*, so a feature window is never
  warmed with samples hours old. Series without enough history stay *cold* (not
  scored, counted in a gauge) and are retried after 15 s, then at doubling intervals up
  to 10 minutes: on a fresh stack the detector starts while the writer is still storing
  the backfill, and is warm within a minute of the writer catching up. After
  each UTC midnight (plus 2 minutes for late samples) the baselines are refitted from
  the database in a background thread while scoring continues with the old ones.
- Anomalies left open by a previous run are closed at start-up
  (`details.closed_by = detector_restart`).

## Consequences

- This refines ADR-0008: the database is read at start-up **and** once a day for the
  refit, always off the scoring path. A slow or unavailable database delays a refit or
  the warm-up of cold series; it never delays scoring of warm ones.
- Offline, the first baseline of a split is fitted at a midnight; online, the first one
  is fitted at start-up time. The seasonal component is the same, the trend level is
  fresher online.
- A baseline needs two days of history covering at least 80 % of its window. After a
  long gap in the data (for example a laptop that slept for days with the stack
  paused) every series stays cold until enough live history has accumulated again;
  `make clean && make up` starts over with a fresh backfill.
- Window features stay unusual for up to 20 samples (5 minutes) after a fault ends.
  Offline these follow-up alarms fall inside the tolerance; online they can open a
  second, short anomaly right after the first one closes. Alert deduplication and
  cooldown (Phase 4) have to absorb them.
- Changing anything in `ml/` retrains the bundle on the next image build (73 s of
  training on 16 cores, longer on CI runners). The backend image grows from 286 MB to
  675 MB with the scientific Python stack (NumPy, SciPy, pandas, scikit-learn,
  statsmodels), after removing their bundled test suites.
- The deployed model matches the evaluated one when the image is built from the same
  commit. Training is not bit-identical across operating systems: the Isolation Forest
  trained on Linux scores slightly differently from one trained on Windows
  (`docs/evaluation.md`, *Platform sensitivity*). The model card records the training
  seeds, splits, library versions and validation scores of the bundle actually shipped.
