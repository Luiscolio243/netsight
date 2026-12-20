"""End-to-end checks of the API and the dashboard through the nginx proxy (``make up``).

Everything goes through the web container, as a browser would: static files, REST, the
refresh cookie and the live WebSocket. Credentials default to the local compose values
and can be overridden with ``NETSIGHT_IT_*`` environment variables.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
import pytest
from websockets.asyncio.client import connect

pytestmark = pytest.mark.compose

WEB_URL = os.environ.get("NETSIGHT_IT_WEB_URL", "http://127.0.0.1:8081")
SIMULATOR_URL = os.environ.get("NETSIGHT_IT_SIMULATOR_URL", "http://127.0.0.1:8091")
DATABASE_HOST = os.environ.get("NETSIGHT_IT_DATABASE_HOST", "127.0.0.1:5434")
ADMIN_USER = os.environ.get("NETSIGHT_IT_ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("NETSIGHT_IT_ADMIN_PASSWORD", "netsight")
READER_USER = os.environ.get("NETSIGHT_IT_READER_USER", "grafana_reader")
READER_PASSWORD = os.environ.get("NETSIGHT_IT_READER_PASSWORD", "netsight-reader")


@pytest.fixture
async def web() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=WEB_URL, timeout=10) as client:
        try:
            await client.get("/healthz")
        except httpx.TransportError as exc:
            pytest.fail(f"dashboard not reachable at {WEB_URL} ({exc}); run `make up` first")
        yield client


async def login(client: httpx.AsyncClient) -> str:
    response = await client.post(
        "/api/v1/auth/login", json={"username": ADMIN_USER, "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 200, response.text
    token: str = response.json()["access_token"]
    return token


async def simulated_devices() -> list[str]:
    async with httpx.AsyncClient(base_url=SIMULATOR_URL, timeout=10) as client:
        return sorted(d["name"] for d in (await client.get("/devices")).json())


async def test_dashboard_is_served_with_security_headers(web: httpx.AsyncClient) -> None:
    index = await web.get("/devices/core-rtr-01")  # client-side route: SPA fallback
    assert index.status_code == 200
    assert '<div id="root">' in index.text
    assert index.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in index.headers["content-security-policy"]
    assert index.headers["cache-control"] == "no-cache"
    asset = index.text.split('src="', 1)[1].split('"', 1)[0]
    script = await web.get(asset)
    assert script.status_code == 200
    assert "immutable" in script.headers["cache-control"]


async def test_login_browse_and_refresh(web: httpx.AsyncClient) -> None:
    assert (await web.get("/api/v1/devices")).status_code == 401
    token = await login(web)
    assert web.cookies.get("netsight_refresh", path="/api/v1/auth") is not None
    auth = {"Authorization": f"Bearer {token}"}

    page = (await web.get("/api/v1/devices", headers=auth, params={"limit": 500})).json()
    listed = {d["name"]: d for d in page["items"]}
    expected = await simulated_devices()
    assert sorted(listed) == expected
    assert all(listed[name]["status"] == "up" for name in expected)

    name = expected[0]
    detail = (await web.get(f"/api/v1/devices/{name}", headers=auth)).json()
    assert detail["interfaces"], "interface inventory missing"
    end = datetime.now(UTC)
    metrics = await web.get(
        f"/api/v1/devices/{name}/metrics",
        headers=auth,
        params={
            "metric": ["cpu_pct", "if_in_bps"],
            "start": (end - timedelta(hours=1)).isoformat(),
            "end": end.isoformat(),
        },
    )
    assert metrics.status_code == 200, metrics.text
    body = metrics.json()
    assert body["resolution"] == "raw"
    cpu = [s for s in body["series"] if s["metric"] == "cpu_pct"]
    assert cpu
    assert len(cpu[0]["t"]) > 10

    refreshed = await web.post("/api/v1/auth/refresh")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["access_token"] != token


async def test_live_metrics_over_websocket() -> None:
    async with httpx.AsyncClient(base_url=WEB_URL, timeout=10) as client:
        token = await login(client)
    device = (await simulated_devices())[0]
    url = WEB_URL.replace("http", "ws", 1) + "/api/v1/ws/live"
    async with connect(url, open_timeout=10) as socket:
        await socket.send(json.dumps({"type": "auth", "token": token}))
        ready = json.loads(await socket.recv(decode=True))
        assert ready["type"] == "ready"
        await socket.send(json.dumps({"type": "subscribe", "devices": [device]}))

        received: list[dict[str, Any]] = []
        lags_ms: list[float] = []
        deadline = time.monotonic() + 45  # SNMP every 15 s, probes every 10 s
        while time.monotonic() < deadline and len(received) < 3:
            message = json.loads(await socket.recv(decode=True))
            if message["type"] == "metrics":
                lags_ms.append(time.time() * 1000 - message["ingested_at_ms"])
                received.append(message)
    assert received, "no live metrics within 45 s"
    assert {m["device"] for m in received} == {device}
    assert all(m["samples"] for m in received)
    print(f"\nlive push lag (bus -> client, via nginx): {[round(x) for x in lags_ms]} ms")
    assert max(lags_ms) < 2_000


async def test_read_only_role_cannot_read_users() -> None:
    dsn = f"postgresql://{READER_USER}:{READER_PASSWORD}@{DATABASE_HOST}/netsight"
    connection = await asyncpg.connect(dsn, timeout=5)
    try:
        assert await connection.fetchval("SELECT count(*) > 0 FROM samples_5m")
        assert await connection.fetchval("SELECT count(*) >= 0 FROM anomalies") is True
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.fetch("SELECT * FROM users")
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await connection.execute("DELETE FROM samples")
    finally:
        await connection.close()
