"""End-to-end checks against the running docker compose stack (``make test-integration``).

Start the stack first (``make up``). Endpoints default to the compose host ports and can
be overridden with ``NETSIGHT_IT_*`` environment variables.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import asyncpg
import httpx
import pytest

pytestmark = pytest.mark.compose

DATABASE_URL = os.environ.get(
    "NETSIGHT_IT_DATABASE_URL", "postgresql://netsight:netsight@127.0.0.1:5434/netsight"
)
SIMULATOR_URL = os.environ.get("NETSIGHT_IT_SIMULATOR_URL", "http://127.0.0.1:8091")
PROMETHEUS_URL = os.environ.get("NETSIGHT_IT_PROMETHEUS_URL", "http://127.0.0.1:9090")
WRITER_METRICS_URL = os.environ.get("NETSIGHT_IT_WRITER_URL", "http://127.0.0.1:9103/metrics")
DETECTOR_METRICS_URL = os.environ.get("NETSIGHT_IT_DETECTOR_URL", "http://127.0.0.1:9104/metrics")
MAILPIT_URL = os.environ.get("NETSIGHT_IT_MAILPIT_URL", "http://127.0.0.1:8025")
ALERT_LATENCY_BUDGET_S = 5.0
"""Success criterion: sample entering the pipeline to the notice being sent."""


@pytest.fixture
async def db() -> AsyncIterator[asyncpg.Connection]:
    try:
        connection = await asyncpg.connect(DATABASE_URL, timeout=5)
    except OSError as exc:
        pytest.fail(f"stack not reachable at {DATABASE_URL} ({exc}); run `make up` first")
    try:
        yield connection
    finally:
        await connection.close()


@pytest.fixture
async def simulator() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=SIMULATOR_URL, timeout=10) as client:
        yield client


async def eventually[T](
    probe: Callable[[], Awaitable[T | None]], *, timeout_s: float, every_s: float = 1.0
) -> tuple[T, float]:
    """Poll until ``probe`` returns a value; returns it and the seconds it took."""
    started = time.monotonic()
    while True:
        value = await probe()
        if value is not None:
            return value, time.monotonic() - started
        if time.monotonic() - started > timeout_s:
            pytest.fail(f"condition not met within {timeout_s:.0f}s")
        await asyncio.sleep(every_s)


async def test_every_simulated_device_reports(
    db: asyncpg.Connection, simulator: httpx.AsyncClient
) -> None:
    devices = {d["name"] for d in (await simulator.get("/devices")).json()}
    rows = await db.fetch(
        """
        SELECT d.name, d.sys_descr, max(s.ts) AS last_sample
        FROM devices d
        JOIN series se ON se.device_id = d.id AND se.metric = 'snmp_up'
        JOIN samples s ON s.series_id = se.id AND s.ts > now() - interval '2 minutes'
        WHERE s.value = 1
        GROUP BY d.name, d.sys_descr
        """
    )
    reporting = {r["name"] for r in rows}
    assert devices <= reporting, f"no live SNMP data from {sorted(devices - reporting)}"
    assert all(r["sys_descr"] for r in rows if r["name"] in devices), "inventory missing"

    probes = await db.fetchval(
        """
        SELECT count(DISTINCT se.device_id) FROM samples s JOIN series se ON se.id = s.series_id
        WHERE se.metric = 'probe_rtt_ms' AND s.ts > now() - interval '2 minutes'
        """
    )
    assert probes >= len(devices)


async def test_history_and_rollups(db: asyncpg.Connection) -> None:
    oldest = await db.fetchval("SELECT min(ts) FROM samples")
    span = await db.fetchval("SELECT now() - $1::timestamptz", oldest)
    assert span.total_seconds() > 86_400, "backfilled history missing"
    buckets = await db.fetchval(
        "SELECT count(*) FROM samples_5m WHERE bucket > now() - interval '1 day'"
    )
    assert buckets > 0


async def test_injected_link_failure_reaches_the_database(
    db: asyncpg.Connection, simulator: httpx.AsyncClient
) -> None:
    device = (await simulator.get("/devices")).json()[-1]
    interface = device["interfaces"][1]["name"]
    response = await simulator.post(
        "/faults",
        json={
            "device": device["name"],
            "kind": "link_down",
            "interface": interface,
            "duration_s": 120,
        },
    )
    assert response.status_code == 201, response.text
    fault = response.json()
    injected_at = fault["start"]

    async def link_down_stored() -> float | None:
        ts = await db.fetchval(
            """
            SELECT min(s.ts) FROM samples s
            JOIN series se ON se.id = s.series_id
            JOIN interfaces i ON i.id = se.interface_id
            JOIN devices d ON d.id = se.device_id
            WHERE d.name = $1 AND i.name = $2 AND se.metric = 'if_oper_up'
              AND s.value = 0 AND s.ts >= to_timestamp($3)
            """,
            device["name"],
            interface,
            injected_at,
        )
        return None if ts is None else ts.timestamp()

    async def syslog_stored() -> int | None:
        count = await db.fetchval(
            """
            SELECT count(*) FROM syslog_events e JOIN devices d ON d.id = e.device_id
            WHERE d.name = $1 AND e.received_at >= to_timestamp($2)
              AND e.message LIKE '%changed state to down%'
            """,
            device["name"],
            injected_at,
        )
        return count or None

    try:
        _, metric_delay = await eventually(link_down_stored, timeout_s=60)
        _, syslog_delay = await eventually(syslog_stored, timeout_s=30)
    finally:
        await simulator.delete(f"/faults/{fault['id']}")
    # Polling interval (15 s) + pipeline; reported for the docs, bounded loosely here.
    print(f"\nlink_down visible in DB after {metric_delay:.1f}s; syslog after {syslog_delay:.1f}s")
    assert metric_delay < 45


async def test_pipeline_metrics_are_scraped() -> None:
    async with httpx.AsyncClient(timeout=10) as client:
        writer = (await client.get(WRITER_METRICS_URL)).text
        targets: dict[str, Any] = (await client.get(f"{PROMETHEUS_URL}/api/v1/targets")).json()
    assert "netsight_writer_ingest_latency_seconds_bucket" in writer
    health = {t["labels"]["job"]: t["health"] for t in targets["data"]["activeTargets"]}
    assert health == {
        "writer": "up",
        "agent": "up",
        "simulator": "up",
        "prometheus": "up",
        "api": "up",
        "detector": "up",
        "alerter": "up",
    }
    dead = [
        line
        for line in writer.splitlines()
        if line.startswith("netsight_bus_dead_lettered_total{") and not line.endswith(" 0.0")
    ]
    assert dead == [], f"messages were dead-lettered: {dead}"


def _gauge(text: str, name: str) -> float:
    for line in text.splitlines():
        if line.startswith(f"{name} "):
            return float(line.split()[1])
    raise AssertionError(f"{name} not exported")


async def detector_warm() -> tuple[float, float]:
    """Wait until the detector has fitted baselines for (nearly) every series. On a fresh
    stack the writer may still be storing the backfill when the detector starts; the
    detector retries cold series after 15 s, then at doubling intervals."""

    async def probe() -> tuple[float, float] | None:
        async with httpx.AsyncClient(timeout=10) as client:
            text = (await client.get(DETECTOR_METRICS_URL)).text
        series = _gauge(text, "netsight_detector_series")
        cold = _gauge(text, "netsight_detector_cold_series")
        return (series, cold) if series > 0 and cold <= 0.1 * series else None

    counts, waited = await eventually(probe, timeout_s=240, every_s=5)
    print(f"\ndetector tracks {counts[0]:.0f} series, {counts[1]:.0f} cold (waited {waited:.0f}s)")
    return counts


async def test_detector_is_warm_after_start() -> None:
    series, cold = await detector_warm()
    assert series > 0
    assert cold <= 0.1 * series


async def test_detector_flags_an_injected_link_down(
    db: asyncpg.Connection, simulator: httpx.AsyncClient
) -> None:
    await detector_warm()
    device = (await simulator.get("/devices")).json()[-2]
    interface = device["interfaces"][1]["name"]
    response = await simulator.post(
        "/faults",
        json={
            "device": device["name"],
            "kind": "link_down",
            "interface": interface,
            "duration_s": 180,
        },
    )
    assert response.status_code == 201, response.text
    fault = response.json()

    async def opened() -> asyncpg.Record | None:
        row: asyncpg.Record | None = await db.fetchrow(
            """
            SELECT a.kind, a.severity, a.summary, a.started_at, a.detected_at
            FROM anomalies a
            JOIN devices d ON d.id = a.device_id
            JOIN interfaces i ON i.id = a.interface_id
            WHERE a.source = 'detector' AND d.name = $1 AND i.name = $2
              AND a.started_at >= to_timestamp($3)
            ORDER BY a.started_at LIMIT 1
            """,
            device["name"],
            interface,
            fault["start"],
        )
        return row

    try:
        row, _ = await eventually(opened, timeout_s=90)
    finally:
        await simulator.delete(f"/faults/{fault['id']}")
    delay = row["started_at"].timestamp() - fault["start"]
    print(f"\ndetector opened {row['kind']} ({row['severity']}) {delay:.1f}s after the fault")
    print(f"summary: {row['summary']}")
    # Two of three 15 s polls must be flagged: about 30 s plus the pipeline.
    assert delay < 60
    assert row["summary"]


async def test_link_down_pages_telegram_and_email(
    db: asyncpg.Connection, simulator: httpx.AsyncClient
) -> None:
    """The whole chain: fault, SNMP poll, ingestion, detector, alerter, both channels."""
    await detector_warm()
    # An interface that alerted in the last minutes would reopen its alert silently (the
    # cooldown), so pick one that did not; the last two devices belong to other tests.
    recent = {
        r["dedup_key"]
        for r in await db.fetch(
            "SELECT dedup_key FROM alerts "
            "WHERE status = 'firing' OR resolved_at > now() - interval '20 minutes'"
        )
    }
    candidates = [
        (d, i["name"])
        for d in (await simulator.get("/devices")).json()[:-2]
        for i in d["interfaces"]
        if i["oper_up"] and f"{d['name']}|{i['name']}|if_oper_up" not in recent
    ]
    assert candidates, "every interface alerted recently; wait for the cooldown"
    device, interface = candidates[0]
    response = await simulator.post(
        "/faults",
        json={
            "device": device["name"],
            "kind": "link_down",
            "interface": interface,
            "duration_s": 180,
        },
    )
    assert response.status_code == 201, response.text
    fault = response.json()
    key = f"{device['name']}|{interface}|if_oper_up"

    async def delivered() -> list[asyncpg.Record] | None:
        rows: list[asyncpg.Record] = await db.fetch(
            """
            SELECT n.channel, n.status, n.error,
                   extract(epoch FROM n.notified_at - n.sample_ingested_at) AS latency_s
            FROM alerts a JOIN notifications n ON n.alert_id = a.id
            WHERE a.dedup_key = $1 AND a.fired_at >= to_timestamp($2) AND n.kind = 'fired'
            ORDER BY n.channel
            """,
            key,
            fault["start"],
        )
        failed = [r for r in rows if r["status"] == "failed"]
        assert not failed, f"notices failed: {[dict(r) for r in failed]}"
        sent = [r for r in rows if r["status"] == "sent"]
        return rows if rows and len(sent) == len(rows) else None

    try:
        rows, waited = await eventually(delivered, timeout_s=150, every_s=1.0)
        # The interface's traffic falls with the link (same poll or the next two): it is
        # grouped under the link's alert, and nobody gets a second alert for it.
        await asyncio.sleep(35)
        others = await db.fetch(
            """
            SELECT dedup_key FROM alerts
            WHERE dedup_key = ANY($1::text[]) AND fired_at >= to_timestamp($2)
            """,
            [f"{device['name']}|{interface}|{metric}" for metric in ("if_in_bps", "if_out_bps")],
            fault["start"],
        )
        grouped = await db.fetchval(
            "SELECT occurrences FROM alerts WHERE dedup_key = $1 AND fired_at >= to_timestamp($2)",
            key,
            fault["start"],
        )
    finally:
        await simulator.delete(f"/faults/{fault['id']}")
    print(f"\nanomalies grouped under the link alert: {grouped}")
    assert [r["dedup_key"] for r in others] == []
    latency = {r["channel"]: float(r["latency_s"]) for r in rows}
    print(f"\nlink_down paged after {waited:.1f}s; alert latency per channel: {latency}")
    assert set(latency) == {"email", "telegram"}
    assert max(latency.values()) < ALERT_LATENCY_BUDGET_S

    title = f"Enlace {interface} caído"
    messages = (await simulator.get("/telegram/messages")).json()
    photo = next((m for m in messages if title in m["text"] and device["name"] in m["text"]), None)
    assert photo is not None, "no Telegram message for the alert"
    assert photo["photo_bytes"] > 1000
    assert photo["parse_mode"] == "HTML"

    async with httpx.AsyncClient(base_url=MAILPIT_URL, timeout=10) as mailpit:
        found = (await mailpit.get("/api/v1/search", params={"query": f'subject:"{title}"'})).json()
        mails = [m for m in found["messages"] if device["name"] in m["Subject"]]
        assert mails, "no email for the alert"
        mail = (await mailpit.get(f"/api/v1/message/{mails[0]['ID']}")).json()
    assert "Desde:" in mail["Text"]
    assert any(part["ContentType"] == "image/png" for part in mail["Inline"])
