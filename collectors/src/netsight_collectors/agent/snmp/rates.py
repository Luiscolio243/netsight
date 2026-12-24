"""Counter-to-rate conversion with wrap and reset handling (ADR-0005, ADR-0015)."""

from __future__ import annotations

from collections.abc import Hashable

COUNTER32 = 32
COUNTER64 = 64


def counter_delta(previous: int, current: int, bits: int) -> int | None:
    """Increase of a cumulative counter between two reads.

    Returns ``None`` when the decrease cannot be explained by a wrap (the counter was
    reset, e.g. by ``clear counters`` or a reboot), so the caller drops the interval
    instead of emitting a bogus spike. A 64-bit counter never wraps in practice
    (~58 years at 100 Gbit/s), so any decrease is treated as a reset; a 32-bit counter
    is assumed to have wrapped only if it was in the upper half of its range.
    """
    if current >= previous:
        return current - previous
    modulus = 1 << bits
    if bits == COUNTER32 and previous >= modulus // 2:
        return current + modulus - previous
    return None


class RateTracker:
    """Remembers the last read of every counter and turns new reads into rates."""

    def __init__(self) -> None:
        self._last: dict[Hashable, tuple[int, float]] = {}

    def rate(self, key: Hashable, value: int, now: float, *, bits: int) -> float | None:
        """Per-second rate since the previous read of ``key`` (``None`` on the first read).

        ``now`` is on the clock that runs with the counter (the device's uptime). While it
        does not advance, the older read is kept and its increase counts later.
        """
        previous = self._last.get(key)
        if previous is not None and now == previous[1]:
            return None
        self._last[key] = (value, now)
        if previous is None:
            return None
        prev_value, prev_time = previous
        elapsed = now - prev_time
        if elapsed <= 0:
            return None
        delta = counter_delta(prev_value, value, bits)
        if delta is None:
            return None
        return delta / elapsed

    def forget(self, prefix: Hashable | None = None) -> None:
        """Drop all remembered counters, or those whose tuple key starts with ``prefix``."""
        if prefix is None:
            self._last.clear()
            return
        for key in [k for k in self._last if isinstance(k, tuple) and k and k[0] == prefix]:
            del self._last[key]
