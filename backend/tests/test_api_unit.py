"""API building blocks that need no database: auth, pagination, resolution, live hub."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import HTTPException

from netsight_backend.api import queries
from netsight_backend.api.live import LiveHub
from netsight_backend.api.pagination import decode_cursor, encode_cursor
from netsight_backend.auth import passwords, throttle
from netsight_backend.auth.throttle import LoginThrottle
from netsight_backend.auth.tokens import TokenError, TokenService
from netsight_backend.settings import ApiSettings, BootstrapSettings
from netsight_common.bus import BusError, Delivery, InMemoryBus
from netsight_common.schemas import MetricBatch, Sample, Topic, encode

SECRET = "x" * 40


# --------------------------------------------------------------------------- passwords
def test_password_hash_roundtrip() -> None:
    hashed = passwords.hash_password("correct horse")
    assert hashed.startswith("$argon2id$")
    assert passwords.verify_password(hashed, "correct horse")
    assert not passwords.verify_password(hashed, "wrong horse")
    assert not passwords.verify_password("not-a-hash", "correct horse")
    assert not passwords.needs_rehash(hashed)
    assert passwords.needs_rehash("not-a-hash")


async def test_async_password_helpers() -> None:
    hashed = await passwords.hash_password_async("s3cret-pass")
    assert await passwords.verify_password_async(hashed, "s3cret-pass")
    assert not await passwords.verify_password_async(None, "s3cret-pass")


# --------------------------------------------------------------------------- tokens
def test_access_and_refresh_tokens_roundtrip() -> None:
    tokens = TokenService(SECRET, access_ttl_s=900, refresh_ttl_s=3600)
    access = tokens.issue_access(7, "admin")
    claims = tokens.decode_access(access.token)
    assert (claims.user_id, claims.role) == (7, "admin")
    assert claims.expires_at == access.expires_at
    refresh = tokens.decode_refresh(tokens.issue_refresh(7, 3).token)
    assert (refresh.user_id, refresh.version) == (7, 3)
    assert tokens.refresh_ttl_s == 3600


def test_tokens_are_not_interchangeable() -> None:
    tokens = TokenService(SECRET, access_ttl_s=900, refresh_ttl_s=3600)
    with pytest.raises(TokenError):
        tokens.decode_access(tokens.issue_refresh(1, 0).token)
    with pytest.raises(TokenError):
        tokens.decode_refresh(tokens.issue_access(1, "viewer").token)


def test_expired_forged_and_malformed_tokens_are_rejected() -> None:
    past = TokenService(
        SECRET, access_ttl_s=60, refresh_ttl_s=300, clock=lambda: time.time() - 3600
    )
    tokens = TokenService(SECRET, access_ttl_s=900, refresh_ttl_s=3600)
    other = TokenService("y" * 40, access_ttl_s=900, refresh_ttl_s=3600)
    with pytest.raises(TokenError):
        tokens.decode_access(past.issue_access(1, "admin").token)
    with pytest.raises(TokenError):
        tokens.decode_access(other.issue_access(1, "admin").token)
    with pytest.raises(TokenError):
        tokens.decode_access("not.a.token")
    unsigned = jwt.encode({"sub": "1"}, "", algorithm="none")
    with pytest.raises(TokenError):
        tokens.decode_access(unsigned)


def test_tokens_with_bad_claims_are_rejected() -> None:
    tokens = TokenService(SECRET, access_ttl_s=900, refresh_ttl_s=3600)
    now = int(time.time())
    base = {"iss": "netsight", "iat": now, "exp": now + 60}
    bad_sub = jwt.encode({**base, "aud": "netsight-api", "sub": "abc", "role": "admin"}, SECRET)
    bad_role = jwt.encode({**base, "aud": "netsight-api", "sub": "1", "role": 5}, SECRET)
    bad_ver = jwt.encode({**base, "aud": "netsight-refresh", "sub": "1", "ver": "1"}, SECRET)
    for token, decode in (
        (bad_sub, tokens.decode_access),
        (bad_role, tokens.decode_access),
        (bad_ver, tokens.decode_refresh),
    ):
        with pytest.raises(TokenError):
            decode(token)


def test_short_secret_is_refused() -> None:
    with pytest.raises(ValueError, match="at least 32"):
        TokenService("short", access_ttl_s=900, refresh_ttl_s=3600)


# --------------------------------------------------------------------------- throttle
class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_throttle_blocks_after_repeated_failures_until_the_window_passes() -> None:
    clock = Clock()
    guard = LoginThrottle(max_failures=3, window_s=60, clock=clock)
    for _ in range(3):
        assert guard.retry_after("bob|1.2.3.4") == 0
        guard.failure("bob|1.2.3.4")
        clock.now += 1
    assert guard.retry_after("bob|1.2.3.4") == pytest.approx(57)
    assert guard.retry_after("alice|1.2.3.4") == 0  # other keys are not affected
    clock.now += 58
    assert guard.retry_after("bob|1.2.3.4") == 0


def test_throttle_success_resets_and_memory_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    guard = LoginThrottle(max_failures=2, window_s=60, clock=clock)
    guard.failure("k")
    guard.failure("k")
    assert guard.retry_after("k") > 0
    guard.success("k")
    assert guard.retry_after("k") == 0

    monkeypatch.setattr(throttle, "MAX_KEYS", 3)
    for key in "abcdef":
        guard.failure(key)
    assert len(guard._failures) <= 3


# --------------------------------------------------------------------------- pagination
def test_cursor_roundtrip() -> None:
    moment = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    cursor = encode_cursor(moment, 42)
    assert decode_cursor(cursor, (datetime, int)) == (moment, 42)
    assert decode_cursor(encode_cursor("sw-01"), (str,)) == ("sw-01",)


@pytest.mark.parametrize(
    ("cursor", "types"),
    [
        ("%%%", (str,)),
        (encode_cursor("a", "b"), (str,)),
        (encode_cursor("a"), (int,)),
        (encode_cursor(True), (int,)),
        (encode_cursor("2026-12-20T10:00:00"), (datetime,)),
        ("a" * 600, (str,)),
    ],
)
def test_invalid_cursors_are_rejected(cursor: str, types: tuple[type, ...]) -> None:
    with pytest.raises(HTTPException) as exc:
        decode_cursor(cursor, types)
    assert exc.value.status_code == 400


# --------------------------------------------------------------------------- resolution
@pytest.mark.parametrize(
    ("span", "expected"),
    [
        (timedelta(hours=1), "raw"),
        (timedelta(hours=6), "raw"),
        (timedelta(hours=24), "5m"),
        (timedelta(days=7), "5m"),
        (timedelta(days=30), "1h"),
    ],
)
def test_pick_resolution(span: timedelta, expected: str) -> None:
    assert queries.pick_resolution(span).name == expected


def test_align_down() -> None:
    moment = datetime(2026, 12, 20, 10, 7, 30, tzinfo=UTC)
    assert queries.align_down(moment, timedelta(minutes=5)) == moment.replace(minute=5, second=0)
    assert queries.align_down(moment, timedelta(hours=1)) == moment.replace(minute=0, second=0)


# --------------------------------------------------------------------------- live hub
def _batch(device: str, value: float = 1.0) -> bytes:
    return encode(
        MetricBatch(
            device=device,
            ts=datetime.now(tz=UTC),
            source="snmp",
            agent="edge-1",
            samples=(Sample(metric="cpu_pct", value=value),),
        )
    )


def _delivery(payload: bytes) -> Delivery:
    return Delivery(id="1-0", topic=Topic.METRICS, payload=payload, attempt=1, ingested_at_ms=1_000)


def test_hub_routes_batches_by_device_and_drops_for_slow_clients() -> None:
    hub = LiveHub(InMemoryBus(), queue_size=2)
    r1, everything, nothing = hub.subscribe(), hub.subscribe(), hub.subscribe()
    r1.devices = frozenset({"r1"})
    everything.devices = None
    assert hub.clients == 3

    assert hub.dispatch(_delivery(_batch("r1"))) == 2
    assert hub.dispatch(_delivery(_batch("r2"))) == 1
    assert hub.dispatch(_delivery(b"not json")) == 0
    assert nothing.queue.empty()
    message = r1.queue.get_nowait()
    assert message.device == "r1"
    assert '"type":"metrics"' in message.text
    assert '"ingested_at_ms":1000' in message.text

    for value in range(5):  # the queue (size 2) is already full: each one drops the oldest
        hub.dispatch(_delivery(_batch("r2", value)))
    assert everything.queue.qsize() == 2
    assert everything.dropped == 5
    hub.unsubscribe(r1)
    hub.unsubscribe(everything)
    hub.unsubscribe(nothing)
    assert hub.clients == 0


async def test_hub_tails_the_bus_only_while_clients_are_connected() -> None:
    bus = InMemoryBus()
    hub = LiveHub(bus, block_ms=50)
    task = asyncio.create_task(hub.run())
    try:
        await bus.publish(Topic.METRICS, _batch("r1"))  # nobody watching: never delivered
        subscription = hub.subscribe()
        subscription.devices = None
        await asyncio.sleep(0.05)
        await bus.publish(Topic.METRICS, _batch("r1", 2.0))
        message = await asyncio.wait_for(subscription.queue.get(), timeout=2)
        assert '"value":2.0' in message.text
        assert subscription.queue.empty()
        hub.unsubscribe(subscription)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


class BrokenBus(InMemoryBus):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.recovered = asyncio.Event()

    async def tail(
        self, topic: str, cursor: str, *, count: int, block_ms: int
    ) -> tuple[str, list[Delivery]]:
        self.calls += 1
        if self.calls == 1:
            raise BusError("connection refused")
        self.recovered.set()
        return await super().tail(topic, cursor, count=count, block_ms=block_ms)


async def test_hub_retries_when_the_bus_fails() -> None:
    bus = BrokenBus()
    hub = LiveHub(bus, block_ms=20)
    subscription = hub.subscribe()
    subscription.devices = None
    task = asyncio.create_task(hub.run())
    try:
        await asyncio.wait_for(bus.recovered.wait(), timeout=5)
        await bus.publish(Topic.METRICS, _batch("r9"))
        message = await asyncio.wait_for(subscription.queue.get(), timeout=3)
        assert message.device == "r9"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


def test_blank_secrets_count_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    # docker compose passes `NETSIGHT_JWT_SECRET: ${NETSIGHT_JWT_SECRET:-}` as "".
    monkeypatch.setenv("NETSIGHT_JWT_SECRET", "")
    monkeypatch.setenv("NETSIGHT_BOOTSTRAP_ADMIN_PASSWORD", "  ")
    assert ApiSettings().jwt_secret is None
    assert BootstrapSettings().bootstrap_admin_password is None
    monkeypatch.setenv("NETSIGHT_JWT_SECRET", "s" * 32)
    secret = ApiSettings().jwt_secret
    assert secret is not None
    assert secret.get_secret_value() == "s" * 32
