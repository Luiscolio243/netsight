"""Message bus abstraction and implementations."""

from __future__ import annotations

from netsight_common.bus.base import BusError, BusFullError, Delivery, MessageBus
from netsight_common.bus.budgets import StreamBudgets
from netsight_common.bus.consumer import ConsumerOptions, Handler, Rejected, StreamConsumer
from netsight_common.bus.memory import InMemoryBus
from netsight_common.bus.redis_streams import RedisStreamsBus


def create_bus(url: str) -> MessageBus:
    """Build a bus from a URL: ``redis://host:6379/0`` or ``memory://``.

    The memory budget of each Redis stream comes from ``NETSIGHT_BUS_BUDGET_*``
    (:class:`StreamBudgets`), so every service that publishes reads the same variables.
    """
    if url.startswith(("redis://", "rediss://", "unix://")):
        return RedisStreamsBus.from_url(url, budgets=StreamBudgets())
    if url.startswith("memory://"):
        return InMemoryBus()
    msg = f"unsupported bus URL scheme: {url.split(':', 1)[0]!r}"
    raise ValueError(msg)


__all__ = [
    "BusError",
    "BusFullError",
    "ConsumerOptions",
    "Delivery",
    "Handler",
    "InMemoryBus",
    "MessageBus",
    "RedisStreamsBus",
    "Rejected",
    "StreamBudgets",
    "StreamConsumer",
    "create_bus",
]
