"""What an alert says, in Spanish (es-MX): subject, plain text, HTML email, Telegram.

Every notice answers the same questions in the same order: what (metric, device,
interface), since when, how far from normal, how rare, what the device logged around
then, and where to look.
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass
from datetime import datetime, tzinfo
from urllib.parse import quote

from netsight_backend.alerts.store import NoticeContext
from netsight_backend.detection.describe import METRIC_LABELS, format_value

TELEGRAM_CAPTION_MAX = 1024
"""Telegram's limit for a photo caption."""

SEVERITY = {"critical": "CRÍTICA", "warning": "ADVERTENCIA", "info": "INFORMATIVA"}
ICON = {"critical": "🔴", "warning": "🟠", "info": "🔵"}


@dataclass(frozen=True, slots=True)
class Message:
    subject: str
    text: str
    """Plain text: the email's text part and the basis of the others."""
    html: str
    """Email HTML; refers to the chart as ``cid:chart`` when there is one."""
    telegram: str
    """Telegram HTML (``parse_mode=HTML``), short enough for a photo caption."""


def metric_label(metric: str) -> str:
    return METRIC_LABELS.get(metric, metric)


def value_text(metric: str, value: float) -> str:
    if metric == "if_oper_up":
        return "arriba" if value >= 0.5 else "caído"
    return format_value(metric, value)


def rarity_text(score: float | None) -> str | None:
    """``score`` is -log10 of how often normal data looks like this."""
    if score is None or not math.isfinite(score) or score <= 0:
        return None
    if score >= 12:
        return "menos de 1 de cada un billón de muestras normales"
    odds = 10.0**score
    digits = max(0, math.floor(math.log10(odds)) - 1)
    rounded = round(odds / 10**digits) * 10**digits  # two significant figures
    return f"1 de cada {rounded:,.0f} muestras normales"


def duration_text(seconds: float) -> str:
    seconds = max(0, round(seconds))
    if seconds < 60:
        return f"{seconds} s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {secs} s" if secs and minutes < 10 else f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def when_text(at: datetime, tz: tzinfo) -> str:
    local = at.astimezone(tz)
    return local.strftime("%d/%m/%Y %H:%M:%S %Z").strip()


def _header(ctx: NoticeContext) -> str:
    severity = SEVERITY.get(ctx.severity, ctx.severity.upper())
    if ctx.kind == "resolved":
        return f"✅ Resuelta · {ctx.title}"
    if ctx.kind == "escalated":
        return f"⬆️ Subió a {severity} · {ctx.title}"
    if ctx.kind == "reopened":
        return f"🔁 Volvió · {severity} · {ctx.title}"
    return f"{ICON.get(ctx.severity, '')} {severity} · {ctx.title}".strip()


def _facts(ctx: NoticeContext, tz: tzinfo, now: datetime) -> list[str]:
    a = ctx.anomaly
    lines = []
    what = [ctx.device]
    if a is not None:
        if a.interface:
            what.append(a.interface)
        what.append(metric_label(a.metric))
    lines.append(" · ".join(what))
    if ctx.kind == "resolved":
        end = ctx.resolved_at or now
        lines.append(f"Duración: {duration_text((end - ctx.fired_at).total_seconds())}")
        lines.append(f"Inicio: {when_text(ctx.fired_at, tz)}")
        lines.append(f"Fin: {when_text(end, tz)}")
        if ctx.occurrences > 1:
            lines.append(f"Anomalías agrupadas en esta alerta: {ctx.occurrences}")
        return lines
    if a is None:
        return lines
    ago = duration_text((now - a.started_at).total_seconds())
    lines.append(f"Desde: {when_text(a.started_at, tz)} (hace {ago})")
    if a.value is not None and a.expected is not None:
        if a.metric == "if_oper_up":
            lines.append(f"Estado: {value_text(a.metric, a.value)}")
        else:
            lines.append(
                f"Valor: {value_text(a.metric, a.value)}"
                f" (lo normal a esta hora: {value_text(a.metric, a.expected)})"
            )
    rarity = rarity_text(a.score)
    if rarity is not None:
        lines.append(f"Rareza: {rarity}")
    if ctx.occurrences > 1:
        lines.append(f"Anomalías agrupadas en esta alerta: {ctx.occurrences}")
    return lines


def _syslog(ctx: NoticeContext, tz: tzinfo) -> list[str]:
    return [
        f"{ts.astimezone(tz):%H:%M:%S} {app or '-'}: {message[:160]}"
        for ts, app, message in ctx.syslog
    ]


def device_url(dashboard_url: str, device: str) -> str:
    return f"{dashboard_url.rstrip('/')}/devices/{quote(device, safe='')}"


def render(ctx: NoticeContext, *, tz: tzinfo, dashboard_url: str, now: datetime) -> Message:
    header = _header(ctx)
    facts = _facts(ctx, tz, now)
    syslog = _syslog(ctx, tz)
    link = device_url(dashboard_url, ctx.device)
    subject = f"[NetSight] {header} — {ctx.device}"

    text_lines = [header, "", *facts]
    if syslog:
        text_lines += ["", "Syslog reciente del equipo:", *(f"  {line}" for line in syslog)]
    text_lines += ["", f"Ver en el panel: {link}", f"Alerta #{ctx.alert_id}"]

    esc = html.escape
    parts = [f"<p><b>{esc(header)}</b></p>", "<p>" + "<br>".join(esc(f) for f in facts) + "</p>"]
    if ctx.kind != "resolved" and ctx.today is not None and ctx.today.x.size:
        parts.append('<p><img src="cid:chart" alt="Gráfica de la métrica" width="800"></p>')
    if syslog:
        parts.append("<p>Syslog reciente del equipo:</p><pre>" + esc("\n".join(syslog)) + "</pre>")
    parts.append(
        f'<p><a href="{esc(link, quote=True)}">Ver en el panel</a> · Alerta #{ctx.alert_id}</p>'
    )
    body = "\n".join(parts)
    page = (
        '<!doctype html><html lang="es"><body style="font-family:sans-serif;color:#191919">'
        f"{body}</body></html>"
    )

    telegram = _telegram(header, facts, syslog, link)
    return Message(subject=subject, text="\n".join(text_lines), html=page, telegram=telegram)


def _telegram(header: str, facts: list[str], syslog: list[str], link: str) -> str:
    """Drops whole syslog lines, then whole facts, until it fits a caption; never cuts
    inside a tag or an entity."""
    esc = html.escape
    tail = f'\n<a href="{esc(link, quote=True)}">Ver en el panel</a>'
    facts, syslog = list(facts), list(syslog)
    while True:
        text = f"<b>{esc(header[:200])}</b>\n" + "\n".join(esc(f) for f in facts)
        if syslog:
            text += "\n\n<i>Syslog:</i>\n" + "\n".join(
                f"<code>{esc(line)}</code>" for line in syslog
            )
        text += tail
        if len(text) <= TELEGRAM_CAPTION_MAX or not (syslog or facts):
            return text
        if syslog:
            syslog.pop()
        else:
            facts.pop()
