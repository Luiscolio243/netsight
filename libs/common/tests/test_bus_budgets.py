"""Memory budgets of the streams: configuration, and that the compose stack can hold them."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import fakeredis
import pytest
import yaml

from netsight_common.bus import RedisStreamsBus, StreamBudgets
from netsight_common.schemas import Topic, dead_letter_topic

_MIB = 1024 * 1024
_COMPOSE = Path(__file__).parents[3] / "deploy" / "compose.yaml"
_DEFAULT = re.compile(r"\$\{(\w+):-([^}]*)\}")


def _compose() -> dict[str, Any]:
    """The compose file with every ``${VAR:-default}`` replaced by its default."""
    text = _DEFAULT.sub(lambda m: m.group(2), _COMPOSE.read_text(encoding="utf-8"))
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def test_budgets_are_configurable_per_topic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NETSIGHT_BUS_BUDGET_METRICS_MB", "100")
    monkeypatch.setenv("NETSIGHT_BUS_BUDGET_OTHER_MB", "2")
    budgets = StreamBudgets()
    assert budgets.bytes_for(Topic.METRICS) == 100 * _MIB
    assert budgets.bytes_for(Topic.SYSLOG) == 32 * _MIB
    assert budgets.bytes_for(dead_letter_topic(Topic.METRICS)) == 2 * _MIB
    assert budgets.total_bytes() == (100 + 32 + 8 + 8 + 4 * 2) * _MIB


def test_compose_redis_has_room_for_every_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    services = _compose()["services"]
    command = services["redis"]["command"]
    max_memory = int(command[command.index("--maxmemory") + 1].removesuffix("mb")) * _MIB
    for name, value in services["agent"]["environment"].items():
        if name.startswith("NETSIGHT_BUS_BUDGET_"):
            monkeypatch.setenv(name, str(value))
    assert StreamBudgets().total_bytes() <= 0.75 * max_memory


def test_every_service_that_publishes_gets_the_same_budgets() -> None:
    services = _compose()["services"]
    expected = {f"NETSIGHT_BUS_BUDGET_{field.upper()}" for field in StreamBudgets.model_fields}
    agent = services["agent"]["environment"]
    for name in ("agent", "writer", "detector", "simulator", "backfill"):
        environment = services[name]["environment"]
        assert {key: environment.get(key) for key in expected} == {
            key: agent[key] for key in expected
        }, name


async def test_streams_are_capped_without_memory_usage() -> None:
    """fakeredis has no ``MEMORY USAGE``: the cap falls back to the payload size."""
    client = fakeredis.FakeAsyncRedis()
    bus = RedisStreamsBus(client, budgets=StreamBudgets(metrics_mb=1))
    for _ in range(30):
        await bus.publish_many(Topic.METRICS, [b"x" * 10_000] * 10)
    assert 90 <= await client.xlen(Topic.METRICS) <= 1.1 * _MIB / 10_000
    await bus.close()
