"""``/api/v1/ws/live`` end to end: auth handshake, subscriptions, renewal and expiry.

Starlette's TestClient runs the app (and its lifespan) on its own event loop in a
thread; messages are published to the in-memory bus through that loop's portal.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from netsight_backend.api.app import create_app
from netsight_backend.api.routes import live
from netsight_backend.auth.passwords import hash_password
from netsight_backend.auth.tokens import TokenService
from netsight_backend.settings import ApiSettings
from netsight_common.bus import InMemoryBus
from netsight_common.schemas import MetricBatch, Sample, Topic, encode

pytestmark = pytest.mark.db

SECRET = "ws-secret-" + "z" * 32
WS = "/api/v1/ws/live"


@dataclass
class Live:
    client: TestClient
    bus: InMemoryBus
    token: str
    user_id: int

    def publish(self, device: str, value: float = 1.0) -> None:
        payload = encode(
            MetricBatch(
                device=device,
                ts=datetime.now(tz=UTC),
                source="snmp",
                agent="edge-1",
                samples=(Sample(metric="cpu_pct", value=value),),
            )
        )
        assert self.client.portal is not None
        self.client.portal.call(self.bus.publish, Topic.METRICS, payload)

    @contextmanager
    def connect(self) -> Iterator[WebSocketTestSession]:
        with self.client.websocket_connect(WS) as ws:
            ws.send_json({"type": "auth", "token": self.token})
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            yield ws


async def _make_user(database_url: str) -> int:
    connection = await asyncpg.connect(database_url)
    try:
        await connection.execute("TRUNCATE users RESTART IDENTITY CASCADE")
        user_id: int = await connection.fetchval(
            "INSERT INTO users (username, password_hash, role) VALUES ('ws', $1, 'viewer') "
            "RETURNING id",
            hash_password("ws-password"),
        )
        return user_id
    finally:
        await connection.close()


@pytest.fixture
def live_api(database_url: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Live]:
    monkeypatch.setattr(live, "AUTH_TIMEOUT_S", 0.3)
    user_id = asyncio.run(_make_user(database_url))
    bus = InMemoryBus()
    settings = ApiSettings(database_url=database_url, jwt_secret=SECRET, cookie_secure=False)
    with TestClient(create_app(settings, bus=bus)) as client:
        login = client.post(
            "/api/v1/auth/login", json={"username": "ws", "password": "ws-password"}
        )
        assert login.status_code == 200
        yield Live(client=client, bus=bus, token=login.json()["access_token"], user_id=user_id)


def _drain(ws: WebSocketTestSession) -> None:
    while True:
        ws.receive_text()


def _closed_with(ws: WebSocketTestSession) -> int:
    with pytest.raises(WebSocketDisconnect) as exc:
        _drain(ws)
    return exc.value.code


def _metrics(ws: WebSocketTestSession) -> dict[str, Any]:
    while True:
        message = ws.receive_json()
        if message["type"] == "metrics":
            return message


def test_connections_without_a_valid_token_are_closed(live_api: Live) -> None:
    with live_api.client.websocket_connect(WS) as ws:  # says nothing
        assert _closed_with(ws) == 4401
    with live_api.client.websocket_connect(WS) as ws:
        ws.send_json({"type": "auth", "token": "forged"})
        assert _closed_with(ws) == 4401
    with live_api.client.websocket_connect(WS) as ws:
        ws.send_text("not json")
        assert _closed_with(ws) == 4401
    with live_api.client.websocket_connect(WS) as ws:
        ws.send_json({"type": "subscribe", "devices": "*"})  # skipping auth
        assert _closed_with(ws) == 4401


def test_subscribers_receive_only_their_devices(live_api: Live) -> None:
    with live_api.connect() as ws:
        ws.send_json({"type": "subscribe", "devices": ["r1"]})
        assert ws.receive_json() == {"type": "subscribed", "devices": ["r1"]}
        live_api.publish("r2", 5.0)
        live_api.publish("r1", 7.0)
        message = _metrics(ws)
        assert message["device"] == "r1"
        assert message["samples"] == [{"metric": "cpu_pct", "interface": None, "value": 7.0}]
        assert abs(message["ingested_at_ms"] / 1000 - time.time()) < 60

        ws.send_json({"type": "subscribe", "devices": "*"})
        assert ws.receive_json()["type"] == "subscribed"
        live_api.publish("r2", 9.0)
        assert _metrics(ws)["device"] == "r2"

        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
        ws.send_json({"type": "subscribe", "devices": 42})
        assert ws.receive_json()["type"] == "error"
        ws.send_json({"type": "dance"})
        assert ws.receive_json() == {"type": "error", "detail": "unknown message"}
        ws.send_text("{broken")
        assert ws.receive_json()["type"] == "error"
    pushed = REGISTRY.get_sample_value("netsight_api_ws_push_latency_seconds_count")
    assert pushed is not None
    assert pushed >= 2


def test_tokens_can_be_renewed_and_bad_renewals_close(live_api: Live) -> None:
    other = TokenService(SECRET, access_ttl_s=900, refresh_ttl_s=3600)
    with live_api.connect() as ws:
        fresh = other.issue_access(live_api.user_id, "viewer").token
        ws.send_json({"type": "auth", "token": fresh})
        assert ws.receive_json()["type"] == "ready"
        ws.send_json({"type": "auth", "token": other.issue_access(999, "viewer").token})
        assert _closed_with(ws) == 4401


def test_the_socket_closes_when_the_token_expires(live_api: Live) -> None:
    almost_expired = TokenService(
        SECRET, access_ttl_s=60, refresh_ttl_s=300, clock=lambda: time.time() - 58.5
    ).issue_access(live_api.user_id, "viewer")
    with live_api.client.websocket_connect(WS) as ws:
        ws.send_json({"type": "auth", "token": almost_expired.token})
        assert ws.receive_json()["type"] == "ready"
        started = time.monotonic()
        assert _closed_with(ws) == 4401
        assert time.monotonic() - started < 10
