"""Alert notices: Spanish text, Telegram limits and escaping, the PNG chart."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from netsight_backend.alerts.chart import bucketed, half_hours, render_chart
from netsight_backend.alerts.store import AnomalyFacts, NoticeContext, Series
from netsight_backend.alerts.text import (
    TELEGRAM_CAPTION_MAX,
    duration_text,
    rarity_text,
    render,
    value_text,
)

TZ = ZoneInfo("America/Mexico_City")
NOW = datetime(2026, 12, 23, 20, 40, tzinfo=UTC)
START = NOW - timedelta(minutes=6)
PNG = b"\x89PNG\r\n\x1a\n"


def _ctx(**changes: object) -> NoticeContext:
    t = np.arange((NOW - timedelta(hours=3)).timestamp(), NOW.timestamp(), 10.0)
    anomaly = AnomalyFacts(
        id=7,
        metric="if_in_bps",
        kind="above_normal",
        severity="critical",
        score=7.3,
        started_at=START,
        ended_at=None,
        detected_at=START + timedelta(seconds=17),
        summary="Tráfico de entrada en Te0/0/2 por encima de lo normal: 8.9 Gbps frente a 4.1 Gbps",
        interface_id=1,
        interface="Te0/0/2",
        value=8.9e9,
        expected=4.1e9,
        closed_value=None,
    )
    ctx = NoticeContext(
        notification_id=1,
        kind="fired",
        channel="email",
        pending=True,
        attempts=1,
        alert_id=12,
        severity="critical",
        alert_status="firing",
        title="Tráfico de entrada en Te0/0/2 por encima de lo normal",
        occurrences=1,
        fired_at=START,
        resolved_at=None,
        device="core-rtr-01",
        anomaly=anomaly,
        syslog=[(START - timedelta(seconds=3), "LINK", "Te0/0/2 <down> & out")],
        window=(NOW - timedelta(hours=3), NOW),
        today=Series(t, np.full(t.size, 4e9)),
        yesterday=Series(t - 86_400, np.full(t.size, 4e9)),
    )
    return dataclasses.replace(ctx, **changes)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("score", "text"),
    [
        (5.0, "1 de cada 100,000 muestras normales"),
        (5.6, "1 de cada 400,000 muestras normales"),
        (1.3, "1 de cada 20 muestras normales"),
        (13.0, "menos de 1 de cada un billón de muestras normales"),
        (None, None),
        (0.0, None),
        (float("inf"), None),
    ],
)
def test_rarity(score: float | None, text: str | None) -> None:
    assert rarity_text(score) == text


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(45, "45 s"), (200, "3 min 20 s"), (1500, "25 min"), (3900, "1 h 5 min"), (7200, "2 h")],
)
def test_duration(seconds: float, text: str) -> None:
    assert duration_text(seconds) == text


def test_values_in_operator_terms() -> None:
    assert value_text("if_oper_up", 0.0) == "caído"
    assert value_text("if_oper_up", 1.0) == "arriba"
    assert value_text("if_in_bps", 8.9e9) == "8.9 Gbps"


def test_fired_notice_answers_what_since_how_far_how_rare() -> None:
    m = render(_ctx(), tz=TZ, dashboard_url="http://localhost:8081/", now=NOW)
    assert m.subject == (
        "[NetSight] 🔴 CRÍTICA · Tráfico de entrada en Te0/0/2 por encima de lo normal"
        " — core-rtr-01"
    )
    assert "core-rtr-01 · Te0/0/2 · Tráfico de entrada" in m.text
    assert "Desde: 23/12/2026 14:34:00 CST (hace 6 min)" in m.text
    assert "Valor: 8.9 Gbps (lo normal a esta hora: 4.1 Gbps)" in m.text
    assert "Rareza: 1 de cada 20,000,000 muestras normales" in m.text
    assert "14:33:57 LINK: Te0/0/2 <down> & out" in m.text
    assert "http://localhost:8081/devices/core-rtr-01" in m.text
    assert 'src="cid:chart"' in m.html
    # Device text is escaped in both HTML flavours.
    assert "&lt;down&gt; &amp; out" in m.html
    assert "&lt;down&gt; &amp; out" in m.telegram
    assert m.telegram.startswith("<b>🔴 CRÍTICA")


def test_link_down_says_down_not_a_number() -> None:
    ctx = _ctx()
    assert ctx.anomaly is not None
    link = dataclasses.replace(ctx.anomaly, metric="if_oper_up", value=0.0, expected=1.0)
    m = render(_ctx(anomaly=link), tz=TZ, dashboard_url="http://x", now=NOW)
    assert "Estado: caído" in m.text
    assert "Valor:" not in m.text


def test_telegram_caption_fits_by_dropping_whole_lines() -> None:
    noisy = [(START, "APP", "x" * 160)] * 40
    m = render(_ctx(syslog=noisy), tz=TZ, dashboard_url="http://x", now=NOW)
    assert len(m.telegram) <= TELEGRAM_CAPTION_MAX
    assert m.telegram.count("<code>") == m.telegram.count("</code>")
    assert m.telegram.endswith("Ver en el panel</a>")


def test_resolved_and_reopened_notices() -> None:
    resolved = render(
        _ctx(kind="resolved", alert_status="resolved", resolved_at=START + timedelta(minutes=4),
             occurrences=3, today=None, yesterday=None, syslog=[]),
        tz=TZ, dashboard_url="http://x", now=NOW,
    )  # fmt: skip
    assert resolved.subject.startswith("[NetSight] ✅ Resuelta · ")
    assert "Duración: 4 min" in resolved.text
    assert "Anomalías agrupadas en esta alerta: 3" in resolved.text
    assert "cid:chart" not in resolved.html
    reopened = render(
        _ctx(kind="reopened", occurrences=2), tz=TZ, dashboard_url="http://x", now=NOW
    )
    assert reopened.subject.startswith("[NetSight] 🔁 Volvió · CRÍTICA · ")
    assert "Anomalías agrupadas en esta alerta: 2" in reopened.text
    escalated = render(_ctx(kind="escalated"), tz=TZ, dashboard_url="http://x", now=NOW)
    assert escalated.subject.startswith("[NetSight] ⬆️ Subió a CRÍTICA · ")


def test_device_name_is_url_encoded() -> None:
    m = render(_ctx(device="sw 01/a"), tz=TZ, dashboard_url="http://x", now=NOW)
    assert "http://x/devices/sw%2001%2Fa" in m.text


def test_chart_is_a_png_or_nothing() -> None:
    png = render_chart(_ctx(), TZ)
    assert png is not None
    assert png.startswith(PNG)
    ctx = _ctx()
    assert ctx.anomaly is not None
    link = dataclasses.replace(ctx.anomaly, metric="if_oper_up")
    assert (render_chart(_ctx(anomaly=link), TZ) or b"").startswith(PNG)
    assert render_chart(_ctx(today=Series(np.array([]), np.array([]))), TZ) is None
    assert render_chart(_ctx(anomaly=None), TZ) is None


def test_buckets_keep_a_short_drop_visible() -> None:
    t = np.arange(0.0, 120.0, 10.0)
    x = np.ones(t.size)
    x[3] = 0.0
    low = bucketed(Series(t, x), 0.0, 60.0, low=True)
    assert list(low.x) == [0.0, 1.0]
    mean = bucketed(Series(t, x), 0.0, 60.0, low=False)
    assert list(mean.t) == [30.0, 90.0]
    assert mean.x[0] == pytest.approx(5 / 6)


def test_ticks_fall_on_local_half_hours() -> None:
    india = ZoneInfo("Asia/Kolkata")  # UTC+5:30: local half hours are not UTC ones
    start = datetime(2026, 12, 23, 10, 10, tzinfo=UTC).timestamp()
    ticks = half_hours(start, start + 3600, india)
    assert [f"{datetime.fromtimestamp(t, tz=india):%H:%M}" for t in ticks] == ["16:00", "16:30"]
