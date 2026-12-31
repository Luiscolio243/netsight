"""Broker-agnostic message bus interface (ADR-0001).

Semantics are at-least-once: a message stays pending for its consumer group until it is
acknowledged, and messages left pending by a crashed consumer can be claimed by another
one. Consumers must therefore be idempotent.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


class BusError(Exception):
    """The broker could not complete an operation."""


class BusFullError(BusError):
    """The broker refused a write because its memory is full.

    Nothing a consumer group still needs was dropped to make room. Some messages of the
    call may have been accepted: publish all of them again later (at-least-once).
    """


@dataclass(frozen=True, slots=True)
class Delivery:
    """A message handed to a consumer."""

    id: str
    topic: str
    payload: bytes
    attempt: int
    """1 for the first delivery, incremented each time the message is re-delivered."""
    ingested_at_ms: int
    """Broker clock (ms since epoch) when the message entered the bus."""


class MessageBus(Protocol):
    async def publish(self, topic: str, payload: bytes) -> str:
        """Append one message to a topic and return its id."""
        ...

    async def publish_many(self, topic: str, payloads: Sequence[bytes]) -> list[str]:
        """Append several messages in one round trip, preserving order.

        Raises :class:`BusFullError` if the broker has no memory left for them.
        """
        ...

    async def ensure_group(self, topic: str, group: str, *, from_latest: bool = False) -> None:
        """Create the consumer group (and the topic) if missing.

        A new group starts at the beginning of the retained messages, or with
        ``from_latest`` after the last one (it then sees only messages published later).
        An existing group keeps its position either way.
        """
        ...

    async def read_group(
        self, topic: str, group: str, consumer: str, *, count: int, block_ms: int
    ) -> list[Delivery]:
        """Return up to ``count`` new messages, waiting up to ``block_ms`` for the first."""
        ...

    async def claim_stale(
        self, topic: str, group: str, consumer: str, *, min_idle_ms: int, count: int
    ) -> list[Delivery]:
        """Take over messages pending longer than ``min_idle_ms`` in the group."""
        ...

    async def ack(self, topic: str, group: str, ids: Sequence[str]) -> None:
        """Mark messages as processed by the group."""
        ...

    async def tail(
        self, topic: str, cursor: str, *, count: int, block_ms: int
    ) -> tuple[str, list[Delivery]]:
        """Read up to ``count`` messages after ``cursor``, without a consumer group.

        Every reader sees every message and nothing is acknowledged: this is for live
        views, not for processing. ``cursor="$"`` starts after the newest message present
        now. Returns the cursor for the next call and the messages (``attempt`` is 1).
        """
        ...

    async def group_lag(self, topic: str, group: str) -> int | None:
        """Messages not yet delivered to the group, if the broker can tell."""
        ...

    async def ping(self) -> bool: ...

    async def close(self) -> None: ...


def parse_stream_id(message_id: str) -> tuple[int, int]:
    """Split a ``<ms>-<seq>`` id into its parts."""
    ms, _, seq = message_id.partition("-")
    return int(ms), int(seq or 0)
