"""``/ws/live``: live metric batches over WebSocket.

Protocol (JSON text frames):

1. Client, within 5 s of connecting: ``{"type": "auth", "token": "<access token>"}``.
   Server: ``{"type": "ready", "expires_at": <epoch s>}``, or close code 4401.
2. Client: ``{"type": "subscribe", "devices": ["r1", "sw2"]}`` (or ``"*"`` for every
   device). Server: ``{"type": "subscribed", "devices": ...}``. Re-send to change it.
3. Server: ``{"type": "metrics", "device", "t" (epoch ms), "ingested_at_ms",
   "samples": [{"metric", "interface", "value"}]}`` for each batch of a followed device.
4. Client may send ``{"type": "auth", ...}`` again with a fresh token before the current
   one expires; otherwise the server closes with 4401 at expiry. ``{"type": "ping"}`` is
   answered with ``{"type": "pong"}``.

The token travels in the first message rather than in the URL, so it never ends up in
proxy or access logs.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any

import structlog
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from netsight_backend.api.context import AppContext
from netsight_backend.api.live import Subscription
from netsight_backend.api.observability import WS_CLIENTS, WS_PUSH_LATENCY
from netsight_backend.auth.tokens import AccessClaims, TokenError
from netsight_backend.db.models import User

log = structlog.stdlib.get_logger(__name__)

router = APIRouter(tags=["live"])

AUTH_TIMEOUT_S = 5.0
CLOSE_UNAUTHORIZED = 4401
MAX_DEVICES = 500


@dataclass(slots=True)
class _Session:
    websocket: WebSocket
    context: AppContext
    subscription: Subscription
    claims: AccessClaims
    lock: asyncio.Lock
    renewed: asyncio.Event

    async def send(self, payload: dict[str, Any] | str) -> None:
        text = payload if isinstance(payload, str) else json.dumps(payload)
        async with self.lock:
            await self.websocket.send_text(text)


async def _verify(context: AppContext, token: Any) -> AccessClaims | None:
    if not isinstance(token, str):
        return None
    try:
        claims = context.tokens.decode_access(token)
    except TokenError:
        return None
    async with context.sessions() as session:
        user = await session.get(User, claims.user_id)
    if user is None or not user.is_active:
        return None
    return claims


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    if websocket.application_state == WebSocketState.CONNECTED:
        await websocket.close(code=code, reason=reason)


@router.websocket("/ws/live")
async def live(websocket: WebSocket) -> None:
    context: AppContext = websocket.app.state.context
    await websocket.accept()
    try:
        first = await asyncio.wait_for(websocket.receive_json(), timeout=AUTH_TIMEOUT_S)
    except (TimeoutError, KeyError, ValueError):
        await _close(websocket, CLOSE_UNAUTHORIZED, "authentication required")
        return
    except WebSocketDisconnect:
        return
    claims = (
        await _verify(context, first.get("token"))
        if isinstance(first, dict) and first.get("type") == "auth"
        else None
    )
    if claims is None:
        await _close(websocket, CLOSE_UNAUTHORIZED, "invalid or expired token")
        return

    session = _Session(
        websocket=websocket,
        context=context,
        subscription=context.hub.subscribe(),
        claims=claims,
        lock=asyncio.Lock(),
        renewed=asyncio.Event(),
    )
    WS_CLIENTS.inc()
    try:
        await session.send({"type": "ready", "expires_at": claims.expires_at})
        tasks = {
            asyncio.create_task(_push(session)),
            asyncio.create_task(_receive(session)),
            asyncio.create_task(_expire(session)),
        }
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, WebSocketDisconnect):
                log.warning("live_session_failed", error=repr(exc))
        await _close(websocket, 1000, "bye")
    finally:
        context.hub.unsubscribe(session.subscription)
        WS_CLIENTS.dec()


async def _push(session: _Session) -> None:
    queue = session.subscription.queue
    while True:
        message = await queue.get()
        await session.send(message.text)
        WS_PUSH_LATENCY.observe(max(0.0, time.time() - message.ingested_at_ms / 1000))


async def _expire(session: _Session) -> None:
    """Close the socket when the token expires, unless the client renews it in time."""
    while (remaining := session.claims.expires_at - time.time()) > 0:
        try:
            await asyncio.wait_for(session.renewed.wait(), timeout=remaining)
        except TimeoutError:
            continue  # re-check: the deadline may have moved
        session.renewed.clear()
    await _close(session.websocket, CLOSE_UNAUTHORIZED, "token expired")


async def _receive(session: _Session) -> None:
    while True:
        raw = await session.websocket.receive_text()
        try:
            message = json.loads(raw)
            kind = message.get("type") if isinstance(message, dict) else None
        except ValueError:
            kind = None
        match kind:
            case "subscribe":
                await _subscribe(session, message.get("devices"))
            case "auth":
                claims = await _verify(session.context, message.get("token"))
                if claims is None or claims.user_id != session.claims.user_id:
                    await _close(session.websocket, CLOSE_UNAUTHORIZED, "invalid token")
                    return
                session.claims = claims
                session.renewed.set()
                await session.send({"type": "ready", "expires_at": claims.expires_at})
            case "ping":
                await session.send({"type": "pong"})
            case _:
                await session.send({"type": "error", "detail": "unknown message"})


async def _subscribe(session: _Session, devices: Any) -> None:
    if devices == "*":
        session.subscription.devices = None
    elif (
        isinstance(devices, list)
        and len(devices) <= MAX_DEVICES
        and all(isinstance(d, str) for d in devices)
    ):
        session.subscription.devices = frozenset(devices)
    else:
        await session.send(
            {"type": "error", "detail": f'devices must be "*" or up to {MAX_DEVICES} names'}
        )
        return
    await session.send({"type": "subscribed", "devices": devices})
