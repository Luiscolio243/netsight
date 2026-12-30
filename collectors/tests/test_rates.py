from __future__ import annotations

import pytest

from netsight_collectors.agent.snmp.rates import COUNTER32, COUNTER64, RateTracker, counter_delta


@pytest.mark.parametrize(
    ("previous", "current", "bits", "expected"),
    [
        (100, 150, COUNTER64, 50),
        (100, 100, COUNTER32, 0),
        (2**32 - 10, 5, COUNTER32, 15),  # wrap near the top of a Counter32
        (1000, 10, COUNTER32, None),  # reset, not a wrap
        (2**63, 5, COUNTER64, None),  # a Counter64 never wraps in practice
    ],
)
def test_counter_delta(previous: int, current: int, bits: int, expected: int | None) -> None:
    assert counter_delta(previous, current, bits) == expected


def test_rate_tracker_needs_two_reads() -> None:
    tracker = RateTracker()
    assert tracker.rate("k", 1000, 10.0, bits=COUNTER64) is None
    assert tracker.rate("k", 3000, 20.0, bits=COUNTER64) == 200.0


def test_rate_tracker_drops_reset_intervals_and_recovers() -> None:
    tracker = RateTracker()
    tracker.rate("k", 5000, 0.0, bits=COUNTER32)
    assert tracker.rate("k", 10, 10.0, bits=COUNTER32) is None
    assert tracker.rate("k", 110, 20.0, bits=COUNTER32) == 10.0


def test_rate_tracker_ignores_non_increasing_time() -> None:
    tracker = RateTracker()
    tracker.rate("k", 0, 10.0, bits=COUNTER64)
    assert tracker.rate("k", 100, 10.0, bits=COUNTER64) is None
    # The increase seen while the clock stood still counts in the next interval.
    assert tracker.rate("k", 300, 20.0, bits=COUNTER64) == 30.0


def test_forget_by_device_prefix() -> None:
    tracker = RateTracker()
    tracker.rate(("dev-a", 1), 0, 0.0, bits=COUNTER64)
    tracker.rate(("dev-b", 1), 0, 0.0, bits=COUNTER64)
    tracker.forget("dev-a")
    assert tracker.rate(("dev-a", 1), 100, 1.0, bits=COUNTER64) is None
    assert tracker.rate(("dev-b", 1), 100, 1.0, bits=COUNTER64) == 100.0
    tracker.forget()
    assert tracker.rate(("dev-b", 1), 200, 2.0, bits=COUNTER64) is None
