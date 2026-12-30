"""REST API against a real TimescaleDB (``-m db``)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine

from netsight_backend import seed as seed_module
from netsight_backend.api.app import create_app
from netsight_backend.api.pagination import encode_cursor
from netsight_backend.auth.passwords import hash_password
from netsight_backend.db.bootstrap import ensure_admin, ensure_reader_login
from netsight_backend.db.migrate import main as migrate_main
from netsight_backend.ingest.store import IngestStore
from netsight_backend.seed import SOURCE, seed
from netsight_backend.settings import ApiSettings, DatabaseSettings
from netsight_common.bus import InMemoryBus
from netsight_common.schemas import (
    DeviceInventory,
    InterfaceInfo,
    MetricBatch,
    Sample,
    SyslogEvent,
)
from netsight_common.synth import Fault, FaultKind
from netsight_common.timeutil import utcnow

pytestmark = pytest.mark.db

SECRET = "test-secret-" + "x" * 32
ADMIN = ("admin", "admin-password")
VIEWER = ("viewer", "viewer-password")


@dataclass
class Api:
    app: FastAPI
    client: httpx.AsyncClient
    db: asyncpg.Connection
    store: IngestStore

    async def login(self, username: str, password: str) -> dict[str, str]:
        response = await self.client.post(
            "/api/v1/auth/login", json={"username": username, "password": password}
        )
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    async def get(self, path: str, headers: dict[str, str], **params: Any) -> httpx.Response:
        return await self.client.get(f"/api/v1{path}", headers=headers, params=params)


@pytest.fixture
async def api(
    database_url: str, connection: asyncpg.Connection, store: IngestStore
) -> AsyncIterator[Api]:
    await ensure_admin(connection, *ADMIN)
    await connection.execute(
        "INSERT INTO users (username, password_hash, role) VALUES ($1, $2, 'viewer')",
        VIEWER[0],
        hash_password(VIEWER[1]),
    )
    engine = create_async_engine(DatabaseSettings(database_url=database_url).sqlalchemy_url())
    settings = ApiSettings(
        database_url=database_url,
        jwt_secret=SECRET,
        cookie_secure=False,
        login_max_failures=3,
    )
    app = create_app(settings, engine=engine, bus=InMemoryBus())
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client,
        ):
            yield Api(app=app, client=client, db=connection, store=store)
    finally:
        await engine.dispose()


@pytest.fixture
async def admin(api: Api) -> dict[str, str]:
    return await api.login(*ADMIN)


@pytest.fixture
async def viewer(api: Api) -> dict[str, str]:
    return await api.login(*VIEWER)


# --------------------------------------------------------------------------- auth
async def test_login_sets_a_restricted_refresh_cookie(api: Api) -> None:
    response = await api.client.post(
        "/api/v1/auth/login", json={"username": " Admin ", "password": ADMIN[1]}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    cookie = response.headers["set-cookie"].lower()
    assert "netsight_refresh=" in cookie
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "path=/api/v1/auth" in cookie
    assert await api.db.fetchval("SELECT last_login_at FROM users WHERE username='admin'")


@pytest.mark.parametrize(
    ("username", "password"), [("admin", "wrong-password"), ("nobody", "whatever-pass")]
)
async def test_bad_credentials_are_rejected(api: Api, username: str, password: str) -> None:
    response = await api.client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 401
    assert response.json()["detail"] == "invalid username or password"


async def test_inactive_users_cannot_log_in(api: Api) -> None:
    await api.db.execute("UPDATE users SET is_active = false WHERE username = 'viewer'")
    response = await api.client.post(
        "/api/v1/auth/login", json={"username": VIEWER[0], "password": VIEWER[1]}
    )
    assert response.status_code == 401


async def test_repeated_failures_are_throttled(api: Api) -> None:
    for _ in range(3):
        await api.client.post("/api/v1/auth/login", json={"username": "admin", "password": "x"})
    response = await api.client.post(
        "/api/v1/auth/login", json={"username": ADMIN[0], "password": ADMIN[1]}
    )
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0


async def test_me_requires_a_valid_token(api: Api, viewer: dict[str, str]) -> None:
    me = await api.get("/auth/me", viewer)
    assert me.json()["username"] == "viewer"
    assert me.json()["role"] == "viewer"
    assert (await api.get("/auth/me", {})).status_code == 401
    bad = await api.get("/auth/me", {"Authorization": "Bearer nope"})
    assert bad.status_code == 401
    assert bad.headers["www-authenticate"] == "Bearer"


async def test_refresh_rotates_and_logout_forgets(api: Api) -> None:
    await api.login(*ADMIN)
    refreshed = await api.client.post("/api/v1/auth/refresh")
    assert refreshed.status_code == 200
    token = refreshed.json()["access_token"]
    me = await api.get("/auth/me", {"Authorization": f"Bearer {token}"})
    assert me.json()["username"] == "admin"
    assert "netsight_refresh=" in refreshed.headers["set-cookie"]

    logout = await api.client.post("/api/v1/auth/logout")
    assert logout.status_code == 204
    api.client.cookies.clear()
    assert (await api.client.post("/api/v1/auth/refresh")).status_code == 401


async def test_refresh_with_a_garbage_cookie_clears_it(api: Api) -> None:
    api.client.cookies.set("netsight_refresh", "garbage", path="/api/v1/auth")
    response = await api.client.post("/api/v1/auth/refresh")
    assert response.status_code == 401
    assert "netsight_refresh=" in response.headers["set-cookie"]


async def test_password_change_revokes_other_sessions(api: Api) -> None:
    headers = await api.login(*VIEWER)
    old_cookie = api.client.cookies.get("netsight_refresh")
    wrong = await api.client.post(
        "/api/v1/auth/password",
        headers=headers,
        json={"current_password": "nope", "new_password": "new-viewer-pass"},
    )
    assert wrong.status_code == 400
    changed = await api.client.post(
        "/api/v1/auth/password",
        headers=headers,
        json={"current_password": VIEWER[1], "new_password": "new-viewer-pass"},
    )
    assert changed.status_code == 200
    assert (await api.client.post("/api/v1/auth/refresh")).status_code == 200  # new cookie

    api.client.cookies.clear()
    assert old_cookie is not None
    api.client.cookies.set("netsight_refresh", old_cookie, path="/api/v1/auth")
    assert (await api.client.post("/api/v1/auth/refresh")).status_code == 401
    await api.login("viewer", "new-viewer-pass")


# --------------------------------------------------------------------------- users
async def test_user_administration(api: Api, admin: dict[str, str], viewer: dict[str, str]) -> None:
    assert (await api.get("/users", viewer)).status_code == 403
    created = await api.client.post(
        "/api/v1/users",
        headers=admin,
        json={"username": "Ops.Team", "password": "ops-password", "role": "viewer"},
    )
    assert created.status_code == 201
    user = created.json()
    assert user["username"] == "ops.team"
    duplicate = await api.client.post(
        "/api/v1/users",
        headers=admin,
        json={"username": "ops.team", "password": "ops-password"},
    )
    assert duplicate.status_code == 409
    invalid = await api.client.post(
        "/api/v1/users", headers=admin, json={"username": "x y", "password": "short"}
    )
    assert invalid.status_code == 422
    listed = await api.get("/users", admin)
    assert [u["username"] for u in listed.json()] == ["admin", "ops.team", "viewer"]

    ops = await api.login("ops.team", "ops-password")
    promoted = await api.client.patch(
        f"/api/v1/users/{user['id']}", headers=admin, json={"role": "admin"}
    )
    assert promoted.json()["role"] == "admin"
    deactivated = await api.client.patch(
        f"/api/v1/users/{user['id']}", headers=admin, json={"is_active": False}
    )
    assert deactivated.json()["is_active"] is False
    assert (await api.get("/auth/me", ops)).status_code == 401  # access stops at once

    reset = await api.client.patch(
        f"/api/v1/users/{user['id']}",
        headers=admin,
        json={"is_active": True, "password": "reset-password"},
    )
    assert reset.status_code == 200
    await api.login("ops.team", "reset-password")

    admin_id = await api.db.fetchval("SELECT id FROM users WHERE username = 'admin'")
    selfish = await api.client.patch(
        f"/api/v1/users/{admin_id}", headers=admin, json={"role": "viewer"}
    )
    assert selfish.status_code == 400
    missing = await api.client.patch("/api/v1/users/99999", headers=admin, json={"role": "admin"})
    assert missing.status_code == 404


# --------------------------------------------------------------------------- devices
def _poll(device: str, ts: datetime, *, up: bool = True, cpu: float = 20.0) -> MetricBatch:
    samples = [Sample(metric="snmp_up", value=1.0 if up else 0.0)]
    if up:
        samples += [
            Sample(metric="cpu_pct", value=cpu),
            Sample(metric="mem_used_pct", value=40.0),
            Sample(metric="uptime_s", value=3600.0),
            Sample(metric="if_oper_up", value=1.0, interface="Gi0/1"),
            Sample(metric="if_oper_up", value=0.0, interface="Gi0/2"),
            Sample(metric="if_in_bps", value=1e6 + cpu, interface="Gi0/1"),
            Sample(metric="if_in_bps", value=2e6 + cpu, interface="Gi0/2"),
            Sample(metric="if_out_util_pct", value=12.5, interface="Gi0/1"),
        ]
    return MetricBatch(device=device, ts=ts, source="snmp", agent="edge-1", samples=tuple(samples))


def _probe(device: str, ts: datetime) -> MetricBatch:
    return MetricBatch(
        device=device,
        ts=ts,
        source="probe",
        agent="edge-1",
        samples=(
            Sample(metric="probe_rtt_ms", value=4.5),
            Sample(metric="probe_loss_pct", value=0.0),
        ),
    )


async def _fleet(store: IngestStore) -> datetime:
    """r1 up, r2 down (polled, unreachable), sw-old stale (last poll an hour ago)."""
    now = utcnow().replace(microsecond=0)
    batches = [_poll("r1", now - timedelta(minutes=m), cpu=20 + m) for m in range(0, 180, 5)]
    batches += [_probe("r1", now - timedelta(minutes=1))]
    batches += [_poll("r2", now - timedelta(minutes=30)), _poll("r2", now, up=False)]
    batches += [_poll("sw-old", now - timedelta(hours=1))]
    batches += [_poll("r1", now - timedelta(days=3, minutes=m)) for m in range(0, 120, 10)]
    await store.write_metrics(batches)
    await store.write_inventory(
        DeviceInventory(
            device="r1",
            ts=now,
            agent="edge-1",
            address="10.0.0.1",
            sys_name="r1.lab",
            sys_descr="Simulated router",
            interfaces=(
                InterfaceInfo(name="Gi0/1", index=1, speed_bps=1_000_000_000),
                InterfaceInfo(name="Gi0/2", index=2, speed_bps=1_000_000_000),
            ),
        )
    )
    return now


async def test_device_list_reports_status(api: Api, viewer: dict[str, str]) -> None:
    await _fleet(api.store)
    response = await api.get("/devices", viewer)
    assert response.status_code == 200
    items = {d["name"]: d for d in response.json()["items"]}
    assert {name: d["status"] for name, d in items.items()} == {
        "r1": "up",
        "r2": "down",
        "sw-old": "stale",
    }
    r1 = items["r1"]
    assert r1["cpu_pct"] == 20.0
    assert r1["rtt_ms"] == 4.5
    assert (r1["interfaces_up"], r1["interfaces_total"]) == (1, 2)
    assert r1["address"] == "10.0.0.1"
    assert response.json()["next_cursor"] is None


async def test_device_list_filters_and_pages(api: Api, viewer: dict[str, str]) -> None:
    await _fleet(api.store)
    down = await api.get("/devices", viewer, status="down")
    assert [d["name"] for d in down.json()["items"]] == ["r2"]
    by_address = await api.get("/devices", viewer, q="10.0.0")
    assert [d["name"] for d in by_address.json()["items"]] == ["r1"]

    names: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        page = (await api.get("/devices", viewer, **params)).json()
        names += [d["name"] for d in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert names == ["r1", "r2", "sw-old"]
    assert (await api.get("/devices", viewer, cursor="bogus")).status_code == 400
    assert (await api.get("/devices", {})).status_code == 401


async def test_device_detail(api: Api, viewer: dict[str, str]) -> None:
    await _fleet(api.store)
    detail = (await api.get("/devices/r1", viewer)).json()
    assert detail["sys_descr"] == "Simulated router"
    assert detail["uptime_s"] == 3600.0
    interfaces = {i["name"]: i for i in detail["interfaces"]}
    assert interfaces["Gi0/1"]["oper_up"] is True
    assert interfaces["Gi0/2"]["oper_up"] is False
    assert interfaces["Gi0/1"]["out_util_pct"] == 12.5
    assert interfaces["Gi0/1"]["speed_bps"] == 1_000_000_000
    assert (await api.get("/devices/ghost", viewer)).status_code == 404


async def test_metrics_resolution_follows_the_range(api: Api, viewer: dict[str, str]) -> None:
    now = await _fleet(api.store)
    one_hour = await api.get("/devices/r1/metrics", viewer, metric="cpu_pct")
    body = one_hour.json()
    assert body["resolution"] == "raw"
    (series,) = body["series"]
    assert series["unit"] == "%"
    assert series["min"] is None
    assert len(series["t"]) == len(series["v"]) == 12  # every 5 minutes for the last hour
    assert series["t"] == sorted(series["t"])

    day = await api.get(
        "/devices/r1/metrics",
        viewer,
        metric=["cpu_pct", "if_in_bps"],
        start=(now - timedelta(hours=24)).isoformat(),
        end=(now + timedelta(minutes=1)).isoformat(),
    )
    body = day.json()
    assert body["resolution"] == "5m"
    keyed = {(s["metric"], s["interface"]): s for s in body["series"]}
    assert set(keyed) == {("cpu_pct", None), ("if_in_bps", "Gi0/1"), ("if_in_bps", "Gi0/2")}
    cpu = keyed[("cpu_pct", None)]
    assert len(cpu["t"]) == 36
    assert all(lo <= v <= hi for lo, v, hi in zip(cpu["min"], cpu["v"], cpu["max"], strict=True))

    month = await api.get(
        "/devices/r1/metrics",
        viewer,
        metric="cpu_pct",
        interface="Gi0/1",
        start=(now - timedelta(days=30)).isoformat(),
    )
    body = month.json()
    assert body["resolution"] == "1h"
    polls = [now - timedelta(minutes=m) for m in range(0, 180, 5)]
    polls += [now - timedelta(days=3, minutes=m) for m in range(0, 120, 10)]
    hours = sorted({int(ts.timestamp()) // 3600 * 3_600_000 for ts in polls})
    assert body["series"][0]["t"] == hours  # the interface filter keeps device metrics

    one_interface = await api.get(
        "/devices/r1/metrics", viewer, metric="if_in_bps", interface="Gi0/2"
    )
    assert [s["interface"] for s in one_interface.json()["series"]] == ["Gi0/2"]


@pytest.mark.parametrize(
    "params",
    [
        {"metric": "nonsense"},
        {
            "metric": "cpu_pct",
            "start": "2026-12-20T10:00:00+00:00",
            "end": "2026-12-20T09:00:00+00:00",
        },
        {"metric": "cpu_pct", "start": "2026-12-01T00:00:00+00:00", "resolution": "raw"},
        {"metric": "cpu_pct", "start": "2026-12-20T10:00:00"},
        {},
    ],
)
async def test_metrics_rejects_bad_requests(
    api: Api, viewer: dict[str, str], params: dict[str, str]
) -> None:
    await _fleet(api.store)
    params.setdefault("end", "2026-12-20T12:00:00+00:00") if "start" in params else None
    response = await api.get("/devices/r1/metrics", viewer, **params)
    assert response.status_code == 422


async def test_metrics_of_unknown_devices_and_series(api: Api, viewer: dict[str, str]) -> None:
    await _fleet(api.store)
    assert (await api.get("/devices/ghost/metrics", viewer, metric="cpu_pct")).status_code == 404
    empty = await api.get("/devices/r1/metrics", viewer, metric="probe_jitter_ms")
    assert empty.json()["series"] == []


async def test_metric_catalogue(api: Api, viewer: dict[str, str]) -> None:
    catalogue = {m["name"]: m for m in (await api.get("/meta/metrics", viewer)).json()}
    assert catalogue["if_in_bps"] == {"name": "if_in_bps", "unit": "bit/s", "scope": "interface"}
    assert catalogue["cpu_pct"]["scope"] == "device"


# --------------------------------------------------------------------------- events
async def _anomaly(
    db: asyncpg.Connection,
    device: str,
    started: datetime,
    *,
    ended: datetime | None,
    severity: str = "warning",
    metric: str = "cpu_pct",
) -> None:
    await db.execute(
        """
        INSERT INTO anomalies (device_id, metric, kind, source, severity, score, started_at,
                               ended_at, summary, details)
        SELECT id, $2, 'spike', 'test', $3, 0.9, $4, $5, 'CPU spike', $6::jsonb
        FROM devices WHERE name = $1
        """,
        device,
        metric,
        severity,
        started,
        ended,
        json.dumps({"z": 4.2}),
    )


async def test_anomalies_filters_and_pages(api: Api, viewer: dict[str, str]) -> None:
    now = await _fleet(api.store)
    for hours in range(5):
        await _anomaly(
            api.db,
            "r1",
            now - timedelta(hours=hours + 1),
            ended=now - timedelta(hours=hours + 1) + timedelta(minutes=10),
        )
    await _anomaly(api.db, "r2", now - timedelta(minutes=5), ended=None, severity="critical")

    every = (await api.get("/anomalies", viewer)).json()["items"]
    assert len(every) == 6
    assert every[0]["device"] == "r2"  # newest first
    assert every[0]["ended_at"] is None
    assert every[1]["details"] == {"z": 4.2}

    open_only = (await api.get("/anomalies", viewer, state="open")).json()["items"]
    assert [a["device"] for a in open_only] == ["r2"]
    closed = (await api.get("/anomalies", viewer, state="closed")).json()["items"]
    assert len(closed) == 5
    critical = (await api.get("/anomalies", viewer, severity="critical")).json()["items"]
    assert len(critical) == 1
    windowed = await api.get(
        "/anomalies",
        viewer,
        device="r1",
        metric="cpu_pct",
        source="test",
        start=(now - timedelta(hours=2, minutes=30)).isoformat(),
        end=(now - timedelta(minutes=30)).isoformat(),
    )
    assert len(windowed.json()["items"]) == 2

    seen: list[int] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 4}
        if cursor:
            params["cursor"] = cursor
        page = (await api.get("/anomalies", viewer, **params)).json()
        seen += [a["id"] for a in page["items"]]
        if (cursor := page["next_cursor"]) is None:
            break
    assert seen == [a["id"] for a in every]

    devices = {d["name"]: d for d in (await api.get("/devices", viewer)).json()["items"]}
    assert devices["r2"]["open_anomalies"] == 1
    assert devices["r1"]["open_anomalies"] == 0


async def test_alerts(api: Api, viewer: dict[str, str]) -> None:
    now = await _fleet(api.store)
    await api.db.execute(
        """
        INSERT INTO alerts (device_id, rule, dedup_key, severity, status, title, fired_at,
                            resolved_at)
        SELECT id, 'anomaly', 'r1:cpu', 'warning', 'resolved', 'CPU high', $1, $2
        FROM devices WHERE name = 'r1'
        """,
        now - timedelta(hours=2),
        now - timedelta(hours=1),
    )
    await api.db.execute(
        "INSERT INTO alerts (rule, dedup_key, severity, status, title, fired_at) "
        "VALUES ('pipeline', 'writer', 'critical', 'firing', 'Writer down', $1)",
        now,
    )
    alerts = (await api.get("/alerts", viewer)).json()["items"]
    assert [a["title"] for a in alerts] == ["Writer down", "CPU high"]
    assert alerts[0]["device"] is None
    firing = (await api.get("/alerts", viewer, status="firing")).json()["items"]
    assert [a["title"] for a in firing] == ["Writer down"]
    for_r1 = await api.get(
        "/alerts",
        viewer,
        device="r1",
        severity="warning",
        start=(now - timedelta(hours=3)).isoformat(),
        end=now.isoformat(),
    )
    assert [a["title"] for a in for_r1.json()["items"]] == ["CPU high"]
    page = (await api.get("/alerts", viewer, limit=1)).json()
    second = (await api.get("/alerts", viewer, limit=1, cursor=page["next_cursor"])).json()
    assert second["items"][0]["title"] == "CPU high"
    assert second["next_cursor"] is None


async def test_alert_deliveries(api: Api, viewer: dict[str, str]) -> None:
    now = await _fleet(api.store)
    alert_id = await api.db.fetchval(
        """
        INSERT INTO alerts (device_id, interface_id, metric, kind, rule, dedup_key, severity,
                            status, title, fired_at, occurrences, channels)
        SELECT d.id, i.id, 'if_oper_up', 'link_state', 'criticas', 'r1|Gi0/1|if_oper_up',
               'critical', 'firing', 'Enlace Gi0/1 caído', $1, 3, '{email,telegram}'
        FROM devices d JOIN interfaces i ON i.device_id = d.id AND i.name = 'Gi0/1'
        WHERE d.name = 'r1'
        RETURNING id
        """,
        now,
    )
    await api.db.execute(
        """
        INSERT INTO notifications (alert_id, kind, channel, status, attempts, created_at,
                                   sample_ingested_at, notified_at, error)
        VALUES ($1, 'fired', 'telegram', 'sent', 1, $2, $2,
                $2::timestamptz + interval '1.25 s', NULL),
               ($1, 'fired', 'email', 'pending', 2, $2, $2, NULL, 'smtp: down')
        """,
        alert_id,
        now,
    )
    alert = (await api.get("/alerts", viewer)).json()["items"][0]
    assert (alert["device"], alert["interface"], alert["metric"]) == ("r1", "Gi0/1", "if_oper_up")
    assert alert["occurrences"] == 3
    assert alert["channels"] == ["email", "telegram"]
    telegram, email = alert["deliveries"]
    assert (telegram["channel"], telegram["status"], telegram["latency_s"]) == (
        "telegram",
        "sent",
        1.25,
    )
    assert (email["status"], email["attempts"], email["error"]) == ("pending", 2, "smtp: down")
    assert email["latency_s"] is None


async def test_syslog(api: Api, viewer: dict[str, str]) -> None:
    now = await _fleet(api.store)
    events = [
        SyslogEvent(
            ts=now - timedelta(minutes=i),
            received_at=now,
            source_ip="10.0.0.1",
            device="r1",
            severity=3 if i % 2 else 6,
            app="LINK",
            message=f"Interface Gi0/{i} changed state to {'down' if i % 2 else 'up'} 100%_",
        )
        for i in range(6)
    ]
    events.append(
        SyslogEvent(ts=now, received_at=now, source_ip="10.9.9.9", message="from nowhere")
    )
    await api.store.write_syslog([("edge-1", e) for e in events])

    every = (await api.get("/syslog", viewer)).json()["items"]
    assert len(every) == 7
    assert {e["device"] for e in every} == {"r1", None}
    errors = (await api.get("/syslog", viewer, device="r1", max_severity=3)).json()["items"]
    assert len(errors) == 3
    assert all("down" in e["message"] for e in errors)
    literal = (await api.get("/syslog", viewer, q="100%_")).json()["items"]
    assert len(literal) == 6  # % and _ are matched literally
    window = await api.get(
        "/syslog",
        viewer,
        start=(now - timedelta(minutes=2, seconds=30)).isoformat(),
        end=(now - timedelta(seconds=30)).isoformat(),
    )
    assert len(window.json()["items"]) == 2

    seen: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 3}
        if cursor:
            params["cursor"] = cursor
        page = (await api.get("/syslog", viewer, **params)).json()
        seen += [e["event_id"] for e in page["items"]]
        if (cursor := page["next_cursor"]) is None:
            break
    assert seen == [e["event_id"] for e in every]
    bad = await api.get("/syslog", viewer, cursor=encode_cursor(now, "not-a-uuid"))
    assert bad.status_code == 400


# --------------------------------------------------------------------------- operations
async def test_health_and_metrics_endpoints(api: Api, viewer: dict[str, str]) -> None:
    assert (await api.client.get("/healthz")).json() == {"status": "ok"}
    ready = await api.client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ok", "database": True, "bus": True}
    await api.get("/devices", viewer)
    exposition = (await api.client.get("/metrics/")).text
    assert 'netsight_api_request_duration_seconds_count{method="GET",route="/api/v1/devices"' in (
        exposition
    )
    schema = (await api.client.get("/api/v1/openapi.json")).json()
    assert "/api/v1/devices/{name}/metrics" in schema["paths"]


async def test_readiness_reports_a_broken_bus(api: Api) -> None:
    await api.app.state.context.bus.close()
    ready = await api.client.get("/readyz")
    assert ready.status_code == 503
    assert ready.json()["bus"] is False


# --------------------------------------------------------------------------- bootstrap
async def test_bootstrap_admin_is_created_once(connection: asyncpg.Connection) -> None:
    assert await ensure_admin(connection, "Root", "first-password")
    assert not await ensure_admin(connection, "root", "second-password")
    role = await connection.fetchval("SELECT role FROM users WHERE username = 'root'")
    assert role == "admin"
    with pytest.raises(ValueError, match="at least"):
        await ensure_admin(connection, "other", "short")


async def test_reader_login_can_read_data_but_not_users(
    database_url: str, connection: asyncpg.Connection
) -> None:
    role = f"reader_{uuid.uuid4().hex[:8]}"
    await connection.execute("INSERT INTO devices (name) VALUES ('r1')")
    try:
        await ensure_reader_login(connection, role, "reader-pass-1")
        await ensure_reader_login(connection, role, "reader-pass-2")  # updates the password
        reader_url = database_url.replace("//", f"//{role}:reader-pass-2@", 1).split("@", 1)
        host = database_url.split("@", 1)[1]
        reader = await asyncpg.connect(f"{reader_url[0]}@{host}")
        try:
            assert await reader.fetchval("SELECT count(*) FROM devices") == 1
            assert await reader.fetchval("SELECT count(*) FROM samples_5m") == 0
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await reader.fetchval("SELECT count(*) FROM users")
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await reader.execute("INSERT INTO devices (name) VALUES ('x')")
        finally:
            await reader.close()
    finally:
        database = await connection.fetchval("SELECT current_database()")
        await connection.execute(f'REVOKE CONNECT ON DATABASE "{database}" FROM {role}')
        await connection.execute(f"DROP ROLE {role}")


async def test_migrate_runs_the_bootstrap(
    database_url: str, connection: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NETSIGHT_DATABASE_URL", database_url)
    monkeypatch.setenv("NETSIGHT_BOOTSTRAP_ADMIN_USER", "boot")
    monkeypatch.setenv("NETSIGHT_BOOTSTRAP_ADMIN_PASSWORD", "boot-password")
    await asyncio.to_thread(migrate_main, ["--no-bootstrap"])
    assert await connection.fetchval("SELECT count(*) FROM users") == 0
    await asyncio.to_thread(migrate_main, [])
    assert await connection.fetchval("SELECT role FROM users WHERE username = 'boot'") == "admin"


# --------------------------------------------------------------------------- seed
async def test_seed_loads_faults_as_ground_truth(
    database_url: str, store: IngestStore, connection: asyncpg.Connection
) -> None:
    now = await _fleet(store)
    t = now.timestamp()
    faults = [
        Fault(
            id="f1",
            kind=FaultKind.LINK_DOWN,
            device="r1",
            interface="Gi0/2",
            start=t - 3600,
            end=t - 3000,
        ),
        Fault(id="f2", kind=FaultKind.PACKET_LOSS, device="r1", start=t - 60, end=t + 600),
        Fault(id="f3", kind=FaultKind.SATURATION, device="ghost", start=t - 60, end=t),
        Fault(id="f4", kind=FaultKind.DEGRADATION, device="r1", start=t + 60, end=t + 600),
    ]
    result = await seed(database_url, faults, now=t)
    assert (result.written, result.skipped_unknown_device) == (2, 1)
    again = await seed(database_url, faults, now=t + 700)  # f2 has ended, f4 has run
    assert again.written == 3
    rows = await connection.fetch(
        "SELECT a.external_id, a.metric, a.severity, a.ended_at, a.summary, i.name AS interface "
        "FROM anomalies a LEFT JOIN interfaces i ON i.id = a.interface_id "
        "WHERE a.source = $1 ORDER BY a.external_id",
        SOURCE,
    )
    assert [(r["external_id"], r["metric"], r["severity"]) for r in rows] == [
        ("f1", "if_oper_up", "critical"),
        ("f2", "probe_loss_pct", "warning"),
        ("f4", "cpu_pct", "warning"),
    ]
    assert rows[0]["interface"] == "Gi0/2"
    assert rows[0]["summary"] == "Caída de enlace en Gi0/2 (falla simulada, magnitud 1.00)"
    assert rows[1]["ended_at"] == datetime.fromtimestamp(t + 600, tz=UTC)


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


async def test_seed_command_fetches_from_the_simulator(
    database_url: str,
    store: IngestStore,
    connection: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = await _fleet(store)
    fault = Fault(
        id="f9",
        kind=FaultKind.FLAPPING,
        device="r1",
        interface="Gi0/1",
        start=now.timestamp() - 600,
        end=now.timestamp() - 300,
    )
    requested: list[str] = []

    def urlopen(url: str, timeout: float) -> _FakeResponse:
        requested.append(url)
        return _FakeResponse(json.dumps([fault.model_dump(mode="json")]).encode())

    monkeypatch.setattr(seed_module.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("NETSIGHT_DATABASE_URL", database_url)
    await asyncio.to_thread(seed_module.main, ["--simulator", "http://sim:8090/", "--days", "1"])
    assert requested[0].startswith("http://sim:8090/faults?since=")
    kind = await connection.fetchval("SELECT kind FROM anomalies WHERE external_id = 'f9'")
    assert kind == "flapping"

    with pytest.raises(ValueError, match="http"):
        seed_module.fetch_faults("file:///etc/passwd", 0)
    with pytest.raises(SystemExit) as exc:
        await asyncio.to_thread(seed_module.main, ["--simulator", "ftp://sim"])
    assert exc.value.code == 1
