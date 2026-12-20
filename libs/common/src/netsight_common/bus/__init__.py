"""Message bus abstraction and implementations."""

from __future__ import annotations

from netsight_common.bus.base import BusError, Delivery, MessageBus
from netsight_common.bus.consumer import ConsumerOptions, Handler, Rejected, StreamConsumer
from netsight_common.bus.memory import InMemoryBus
from netsight_common.bus.redis_streams import RedisStreamsBus


def create_bus(url: str, *, maxlen: int = 500_000) -> MessageBus:
    """Build a bus from a URL: ``redis://host:6379/0`` or ``memory://``."""
    if url.startswith(("redis://", "rediss://", "unix://")):
        return RedisStreamsBus.from_url(url, maxlen=maxlen)
    if url.startswith("memory://"):
        return InMemoryBus(maxlen=maxlen)
    msg = f"unsupported bus URL scheme: {url.split(':', 1)[0]!r}"
    raise ValueError(msg)


__all__ = [
    "BusError",
    "ConsumerOptions",
    "Delivery",
    "Handler",
    "InMemoryBus",
    "MessageBus",
    "RedisStreamsBus",
    "Rejected",
    "StreamConsumer",
    "create_bus",
]
