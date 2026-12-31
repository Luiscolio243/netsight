"""The bus's memory guard on the running compose stack: exporter, alert rules, budgets."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import httpx
import pytest

pytestmark = pytest.mark.compose

PROMETHEUS_URL = os.environ.get("NETSIGHT_IT_PROMETHEUS_URL", "http://127.0.0.1:9090")


@pytest.fixture
async def prometheus() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=PROMETHEUS_URL, timeout=10) as client:
        yield client


async def _query(prometheus: httpx.AsyncClient, expr: str) -> dict[str, float]:
    """Instant query; values by the ``group`` label (empty if the series has none)."""
    response = (await prometheus.get("/api/v1/query", params={"query": expr})).raise_for_status()
    return {
        series["metric"].get("group", ""): float(series["value"][1])
        for series in response.json()["data"]["result"]
    }


async def test_redis_is_watched_and_has_memory_left(prometheus: httpx.AsyncClient) -> None:
    assert await _query(prometheus, "redis_up") == {"": 1.0}
    usage = await _query(prometheus, "redis_memory_used_bytes / redis_memory_max_bytes")
    assert 0 < usage[""] < 0.85


async def test_consumer_backlog_is_measured_against_the_capacity(
    prometheus: httpx.AsyncClient,
) -> None:
    ratio = 'netsight:bus_consumer_backlog:ratio{stream="metrics.v1"}'
    backlog = await _query(prometheus, ratio)
    assert {"writer", "detector"} <= backlog.keys()
    assert all(value < 0.5 for value in backlog.values())


async def test_alert_rules_are_loaded_and_quiet(prometheus: httpx.AsyncClient) -> None:
    groups = (await prometheus.get("/api/v1/rules")).raise_for_status().json()["data"]["groups"]
    alerts = {rule["name"]: rule for group in groups for rule in group["rules"] if "alerts" in rule}
    assert {
        "RedisMemoryHigh",
        "RedisWritesRefused",
        "BusConsumerBehind",
        "BusConsumerLosingData",
        "RedisNotMonitored",
    } <= alerts.keys()
    assert [name for name, rule in alerts.items() if rule["state"] == "firing"] == []
    assert [name for name, rule in alerts.items() if rule["health"] != "ok"] == []
