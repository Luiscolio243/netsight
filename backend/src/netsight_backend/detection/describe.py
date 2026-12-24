"""What an operator reads about a detector anomaly: kind, severity and a summary.

Summaries are in Spanish (es-MX), like the rest of the operator-facing text; code, logs
and docs stay in English.
"""

from __future__ import annotations

from typing import Literal

from netsight_ml.datasets import SeriesKey

CRITICAL_MARGIN = 1.5
"""A peak rarity this far above the threshold (about 30x rarer) makes an anomaly critical."""

KIND_LINK = "link_state"
KIND_HIGH = "above_normal"
KIND_LOW = "below_normal"

METRIC_LABELS = {
    "if_oper_up": "Estado del enlace",
    "if_in_bps": "Tráfico de entrada",
    "if_out_bps": "Tráfico de salida",
    "if_in_errors_ps": "Errores de entrada",
    "if_out_discards_ps": "Descartes de salida",
    "cpu_pct": "CPU",
    "mem_used_pct": "Memoria",
    "probe_rtt_ms": "RTT",
    "probe_jitter_ms": "Jitter",
    "probe_loss_pct": "Pérdida de paquetes",
}


def kind_for(metric: str, value: float, expected: float) -> str:
    if metric == "if_oper_up":
        return KIND_LINK
    return KIND_HIGH if value >= expected else KIND_LOW


Severity = Literal["info", "warning", "critical"]


def severity_for(metric: str, peak: float, threshold: float) -> Severity:
    if metric == "if_oper_up" or peak >= threshold + CRITICAL_MARGIN:
        return "critical"
    return "warning"


def _number(value: float, decimals: int) -> str:
    """es-MX style: comma for thousands, point for decimals."""
    return f"{value:,.{decimals}f}"


def format_value(metric: str, value: float) -> str:
    if metric.endswith("_bps"):
        for unit, size in (("Gbps", 1e9), ("Mbps", 1e6), ("kbps", 1e3)):
            if abs(value) >= size:
                return f"{_number(value / size, 1)} {unit}"
        return f"{_number(value, 0)} bps"
    if metric.endswith("_pct"):
        return f"{_number(value, 1)} %"
    if metric.endswith("_ms"):
        return f"{_number(value, 1)} ms"
    if metric.endswith("_ps"):
        return f"{_number(value, 2)}/s"
    return _number(value, 2)


def summary(key: SeriesKey, value: float, expected: float) -> str:
    where = f" en {key.interface}" if key.interface else ""
    if key.metric == "if_oper_up":
        state = "caído" if value < 0.5 else "intermitente"
        name = f" {key.interface}" if key.interface else ""
        return f"Enlace{name} {state}: su estado cambió de forma anómala"
    label = METRIC_LABELS.get(key.metric, key.metric)
    direction = "por encima" if value >= expected else "por debajo"
    return (
        f"{label}{where} {direction} de lo normal: {format_value(key.metric, value)} "
        f"frente a {format_value(key.metric, expected)} esperado"
    )
