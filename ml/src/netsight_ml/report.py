"""Results file, Markdown tables and figures for docs/evaluation.md.

Figures are static PNGs in light mode, drawn with the validated categorical palette in
fixed order (one hue per detector everywhere) and backed by the tables next to them.
The text they contain is in Spanish, like the rest of the documentation.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from netsight_ml.evaluation import EventScore
from netsight_ml.models import MODEL_LABELS, MODELS

PALETTE = ("#257de0", "#f47230", "#00b894", "#f2a600")
TEXT = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#e6e6e6"
FAULT_SHADE = "#ec4647"
KIND_LABELS = {  # same names as the dashboard (frontend/src/lib/labels.ts)
    "link_down": "Caída de enlace",
    "flapping": "Enlace intermitente",
    "saturation": "Saturación",
    "packet_loss": "Pérdida de paquetes",
    "degradation": "Degradación",
}
START = "<!-- results:start -->"
END = "<!-- results:end -->"


def score_dict(score: EventScore, *, devices: int, days: float) -> dict[str, Any]:
    return {
        "events": score.events,
        "detected": score.detected,
        "false_positive_events": score.false_positive_events,
        "false_positives_per_device_day": round(score.false_positive_events / (devices * days), 3),
        "precision": round(score.precision, 4),
        "recall": round(score.recall, 4),
        "f1": round(score.f1, 4),
        "f1_without_link_down": round(score.f1_without("link_down"), 4),
        "delay_median_s": _round(score.delay_median_s),
        "delay_p95_s": _round(score.delay_p95_s),
        "recall_by_kind": {k: list(v) for k, v in score.recall_by_kind.items()},
        "late_by_kind": dict(score.late_by_kind),
    }


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def _seconds(value: float | None) -> str:
    if value is None:
        return "n/d"
    return f"{value:.0f} s" if value < 120 else f"{value / 60:.1f} min"


def markdown(results: dict[str, Any]) -> str:
    test = results["test"]
    lines = [
        START,
        "",
        f"_Generado por `make evaluate` el {results['generated']} (UTC); "
        f"tolerancia {results['protocol']['tolerance_s']:.0f} s, "
        f"agrupación de falsas alarmas {results['protocol']['gap_s']:.0f} s._",
        "",
        "### Set sintético de prueba",
        "",
        f"{test['events']} fallas en {test['devices']} dispositivos durante {test['days']} días "
        "(otras semillas, otra flota, fallas más débiles, otras duraciones, inicios en hora "
        "pico).",
        "",
        "| Detector | Umbral (rareza) | Precision | Recall | **F1** | F1 sin caídas de enlace "
        "| Falsas alarmas / dispositivo-día | Retraso mediana | Retraso p95 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for model in MODELS:
        s = test["models"][model]
        lines.append(
            f"| {MODEL_LABELS[model]} | {results['thresholds'][model]:.1f} "
            f"| {s['precision']:.3f} | {s['recall']:.3f} | **{s['f1']:.3f}** "
            f"| {s['f1_without_link_down']:.3f} | {s['false_positives_per_device_day']:.2f} "
            f"| {_seconds(s['delay_median_s'])} | {_seconds(s['delay_p95_s'])} |"
        )
    kinds = list(KIND_LABELS)
    lines += [
        "",
        "Recall por tipo de falla (detectadas / fallas):",
        "",
        "| Detector | " + " | ".join(KIND_LABELS[k] for k in kinds) + " |",
        "|---|" + "---:|" * len(kinds),
    ]
    for model in MODELS:
        by_kind = test["models"][model]["recall_by_kind"]
        cells = [f"{by_kind[k][0]}/{by_kind[k][1]}" if k in by_kind else "n/d" for k in kinds]
        lines.append(f"| {MODEL_LABELS[model]} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "De esas, las que se detectaron por primera vez **después de que la falla había "
        "terminado** (dentro de la tolerancia de 300 s; en una degradación suele ser la "
        "vuelta a lo normal):",
        "",
        "| Detector | " + " | ".join(KIND_LABELS[k] for k in kinds) + " |",
        "|---|" + "---:|" * len(kinds),
    ]
    for model in MODELS:
        late = test["models"][model].get("late_by_kind", {})
        by_kind = test["models"][model]["recall_by_kind"]
        cells = [f"{late.get(k, 0)}/{by_kind[k][0]}" if k in by_kind else "n/d" for k in kinds]
        lines.append(f"| {MODEL_LABELS[model]} | " + " | ".join(cells) + " |")
    validation = results["validation"]
    lines += [
        "",
        "Set de validación (aquí se eligieron los umbrales): "
        + ", ".join(f"{MODEL_LABELS[m]} F1 {validation['f1'][m]:.3f}" for m in MODELS)
        + ".",
    ]
    nab = results.get("nab")
    if nab:
        lines += [
            "",
            "### NAB (externo)",
            "",
            f"Se puntúan {nab['windows_scored']} de {nab['windows']} ventanas etiquetadas en "
            f"{nab['series']} series (las demás empiezan antes de que los detectores hayan "
            "aprendido lo suficiente).",
            "",
            "| Detector | Precision | Recall | **F1** | Eventos de falsa alarma "
            "| Retraso mediana |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for model, label in nab["labels"].items():
            s = nab["models"][model]
            lines.append(
                f"| {label} | {s['precision']:.3f} | {s['recall']:.3f} | **{s['f1']:.3f}** "
                f"| {s['false_positive_events']} | {_seconds(s['delay_median_s'])} |"
            )
    latency = results.get("inference")
    if latency:
        lines += [
            "",
            "### Latencia de inferencia",
            "",
            f"Features y scores del Isolation Forest para un sondeo de un dispositivo "
            f"({latency['series_per_batch']} series), un solo hilo, "
            f"{latency['batches']} sondeos: p50 {latency['p50_ms']:.1f} ms, "
            f"p95 {latency['p95_ms']:.1f} ms.",
        ]
    lines += ["", END]
    return "\n".join(lines)


def update_document(path: Path, block: str) -> None:
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(re.escape(START) + ".*?" + re.escape(END), re.DOTALL)
    if not pattern.search(text):
        msg = f"{path} has no {START} ... {END} block"
        raise ValueError(msg)
    path.write_text(pattern.sub(lambda _: block, text), encoding="utf-8", newline="\n")


# ----------------------------------------------------------------------------- figures
def _axes(width: float = 7.0, height: float = 3.4) -> tuple[Any, Any]:
    import matplotlib  # noqa: PLC0415

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415

    fig, ax = plt.subplots(figsize=(width, height), dpi=150)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=TEXT_SECONDARY, labelsize=9)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    return fig, ax


def _save(fig: Any, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(path, facecolor="white")
    import matplotlib.pyplot as plt  # noqa: PLC0415

    plt.close(fig)


def plot_threshold_curves(
    curves: dict[str, tuple[Sequence[float], Sequence[float]]],
    chosen: dict[str, float],
    path: Path,
) -> None:
    fig, ax = _axes()
    for i, model in enumerate(MODELS):
        thresholds, f1 = curves[model]
        ax.plot(thresholds, f1, color=PALETTE[i], linewidth=2, label=MODEL_LABELS[model])
        best = chosen[model]
        y = f1[list(thresholds).index(best)]
        ax.plot([best], [y], "o", color=PALETTE[i], markersize=7, markeredgecolor="white")
    ax.set_xlabel(
        "Umbral de rareza (-log10 de la tasa de excedencia en datos normales de entrenamiento)",
        color=TEXT,
        fontsize=9,
    )
    ax.set_ylabel("F1 por evento (validación)", color=TEXT, fontsize=9)
    ax.set_ylim(0, 1)
    ax.legend(frameon=False, fontsize=9, loc="lower center", ncols=3, bbox_to_anchor=(0.5, 1.0))
    _save(fig, path)


def plot_recall_by_kind(test: dict[str, Any], path: Path) -> None:
    fig, ax = _axes()
    kinds = list(KIND_LABELS)
    width = 0.26
    x = np.arange(len(kinds))
    for i, model in enumerate(MODELS):
        by_kind = test["models"][model]["recall_by_kind"]
        values = [by_kind[k][0] / by_kind[k][1] if by_kind.get(k, [0, 0])[1] else 0 for k in kinds]
        bars = ax.bar(x + (i - 1) * (width + 0.02), values, width, color=PALETTE[i],
                      label=MODEL_LABELS[model])  # fmt: skip
        ax.bar_label(bars, labels=[f"{v:.2f}" for v in values], fontsize=7, color=TEXT_SECONDARY,
                     padding=2)  # fmt: skip
    ax.set_xticks(x, [KIND_LABELS[k] for k in kinds])
    ax.set_ylabel("Recall (prueba)", color=TEXT, fontsize=9)
    ax.set_ylim(0, 1.12)
    ax.legend(frameon=False, fontsize=9, loc="lower center", ncols=3, bbox_to_anchor=(0.5, 1.0))
    _save(fig, path)


def plot_delays(delays: dict[str, Sequence[float]], path: Path) -> None:
    fig, ax = _axes()
    for i, model in enumerate(MODELS):
        values = np.sort(np.asarray(delays[model], dtype=np.float64)) / 60.0
        if values.size == 0:
            continue
        share = np.arange(1, values.size + 1) / values.size
        ax.step(values, share, where="post", color=PALETTE[i], linewidth=2,
                label=MODEL_LABELS[model])  # fmt: skip
    ax.set_xscale("log")
    ax.set_xlabel("Retraso de detección (minutos, escala logarítmica)", color=TEXT, fontsize=9)
    ax.set_ylabel("Proporción de fallas detectadas", color=TEXT, fontsize=9)
    ax.set_ylim(0, 1.02)
    ax.legend(frameon=False, fontsize=9, loc="lower center", ncols=3, bbox_to_anchor=(0.5, 1.0))
    _save(fig, path)


def plot_example(
    t: np.ndarray,
    x: np.ndarray,
    *,
    expected: np.ndarray,
    fault: tuple[float, float],
    opened: float | None,
    title: str,
    unit: str,
    path: Path,
) -> None:
    fig, ax = _axes(height=3.0)
    minutes = (t - fault[0]) / 60.0
    ax.axvspan(0, (fault[1] - fault[0]) / 60.0, color=FAULT_SHADE, alpha=0.12, linewidth=0)
    ax.plot(minutes, expected, color=TEXT_SECONDARY, linewidth=1.5, linestyle="--",
            label="Esperado (línea base STL)")  # fmt: skip
    ax.plot(minutes, x, color=PALETTE[0], linewidth=1.2, label="Medido")
    if opened is not None:
        at = (opened - fault[0]) / 60.0
        ax.axvline(at, color=PALETTE[2], linewidth=2)
        left, right = ax.get_xlim()
        on_right = at > (left + right) / 2  # keep the label inside the plot
        ax.annotate(
            f"Isolation Forest abre una anomalía (+{at:.1f} min)",
            (at, ax.get_ylim()[1]),
            xytext=(-4 if on_right else 4, -12),
            textcoords="offset points",
            ha="right" if on_right else "left",
            fontsize=8,
            color=TEXT,
        )
    ax.set_xlabel(
        "Minutos desde el inicio de la falla (sombreado: falla inyectada)", color=TEXT, fontsize=9
    )
    ax.set_ylabel(unit, color=TEXT, fontsize=9)
    ax.set_title(title, color=TEXT, fontsize=10, loc="left")
    ax.legend(frameon=False, fontsize=8, loc="upper left")
    _save(fig, path)
