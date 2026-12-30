"""The PNG attached to an alert: the last hours of the series, the same hours yesterday
as a reference, and the anomaly shaded.

Uses matplotlib's object API (``Figure`` + Agg canvas) rather than ``pyplot``, whose
global state is not thread-safe: the alerter renders in worker threads.
"""

from __future__ import annotations

import io
from datetime import datetime, timedelta, tzinfo

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.ticker import FixedLocator, FuncFormatter

from netsight_backend.alerts.store import NoticeContext, Series
from netsight_backend.alerts.text import metric_label, value_text

MEASURED = "#257de0"
REFERENCE = "#666666"
ANOMALY = "#ec4647"
TEXT = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#e6e6e6"
WIDTH_IN, HEIGHT_IN, DPI = 8.0, 3.3, 120
POINTS = 180
"""Buckets across the window: raw 10-second samples over hours are noise at this size."""


DAY_S = 86_400.0


def _day(ts: float) -> float:
    """Epoch seconds as a matplotlib date (days since 1970-01-01)."""
    return ts / DAY_S


def _days(t: np.ndarray) -> np.ndarray:
    return np.asarray(t, dtype=np.float64) / DAY_S


MIN_BAND = 0.015
"""Narrowest anomaly band, as a share of the window."""
RIGHT_PAD = 0.03
"""Space after the anomaly, as a share of the window."""


def half_hours(start: float, end: float, tz: tzinfo) -> list[float]:
    """Epoch seconds of every local :00 and :30 in ``[start, end]``."""
    local = datetime.fromtimestamp(start, tz=tz)
    tick = local.replace(minute=0, second=0, microsecond=0)
    while tick.timestamp() < start:
        tick += timedelta(minutes=30)
    ticks = []
    while tick.timestamp() <= end:
        ticks.append(tick.timestamp())
        tick += timedelta(minutes=30)
    return ticks


def bucketed(series: Series, start: float, step: float, *, low: bool) -> Series:
    """Mean per bucket (minimum when ``low``: a link that dropped for one sample shows)."""
    if series.t.size == 0:
        return series
    index = np.floor((series.t - start) / step).astype(np.int64)
    keys, first = np.unique(index, return_index=True)
    if low:
        values = np.minimum.reduceat(series.x, first)
    else:
        counts = np.diff(np.append(first, series.x.size))
        values = np.add.reduceat(series.x, first) / counts
    return Series(start + (keys + 0.5) * step, values)


def render_chart(ctx: NoticeContext, tz: tzinfo) -> bytes | None:
    """PNG bytes, or ``None`` when there is nothing to draw."""
    anomaly = ctx.anomaly
    if anomaly is None or ctx.today is None or ctx.today.x.size == 0:
        return None
    fig = Figure(figsize=(WIDTH_IN, HEIGHT_IN), dpi=DPI)
    FigureCanvasAgg(fig)
    ax = fig.add_subplot()
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=TEXT_SECONDARY, labelsize=8)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)

    link = anomaly.metric == "if_oper_up"

    def draw(s: Series, shift: float, **style: object) -> None:
        if link:
            ax.step(_days(s.t + shift), s.x, where="post", **style)  # type: ignore[arg-type]
        else:
            ax.plot(_days(s.t + shift), s.x, **style)  # type: ignore[arg-type]

    origin = ctx.window[0].timestamp()
    step = max(1.0, (ctx.window[1].timestamp() - origin) / POINTS)
    today = bucketed(ctx.today, origin, step, low=link)
    if ctx.yesterday is not None and ctx.yesterday.x.size:
        yesterday = bucketed(ctx.yesterday, origin - 86_400.0, step, low=link)
        draw(
            yesterday,
            DAY_S,
            color=REFERENCE,
            linewidth=1.4,
            linestyle="--",
            label="Mismo horario ayer",
        )
    start = anomaly.started_at.timestamp()
    end = (anomaly.ended_at or ctx.window[1]).timestamp()
    if link and today.t[-1] < end:
        # A state holds until the next poll: carry the last one to the edge, or a link
        # that just went down is a single point at the border.
        today = Series(np.append(today.t, end), np.append(today.x, today.x[-1]))
    draw(today, 0.0, color=MEASURED, linewidth=1.8, label="Hoy")

    # A fresh anomaly lasts seconds of a three-hour window: keep its band visible, and
    # leave room after it so the change does not sit on the frame.
    span = ctx.window[1].timestamp() - origin
    band_end = max(end, start + MIN_BAND * span)
    ax.axvspan(
        _day(start), _day(band_end), color=ANOMALY, alpha=0.14, linewidth=0, label="Anomalía"
    )
    ax.set_xlim(_day(origin), _day(band_end + RIGHT_PAD * span))
    ax.xaxis.set_major_locator(FixedLocator([_day(s) for s in half_hours(origin, end, tz)]))
    ax.xaxis.set_major_formatter(
        FuncFormatter(lambda v, _: f"{datetime.fromtimestamp(v * DAY_S, tz=tz):%H:%M}")
    )
    if link:
        ax.set_yticks([0, 1], labels=["Caído", "Arriba"])
        ax.set_ylim(-0.15, 1.15)
    else:
        ax.yaxis.set_major_formatter(
            FuncFormatter(lambda v, _: value_text(anomaly.metric, float(v)))
        )
    where = f" · {anomaly.interface}" if anomaly.interface else ""
    ax.set_title(
        f"{ctx.device}{where} · {metric_label(anomaly.metric)}",
        color=TEXT, fontsize=10, loc="left",
    )  # fmt: skip
    ax.legend(loc="upper left", fontsize=8, frameon=False, labelcolor=TEXT, ncols=3)
    zone = datetime.fromtimestamp(start, tz=tz).strftime("%Z")
    ax.set_xlabel(f"Hora ({zone})", color=TEXT_SECONDARY, fontsize=8)
    fig.tight_layout()
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", facecolor="white")
    return buffer.getvalue()
