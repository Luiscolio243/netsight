"""Event-level metrics on hand-made cases: boundaries, overlaps and alarm bursts."""

from __future__ import annotations

import pytest

from netsight_ml.evaluation import Detection, Event, score_events


def _any(metric: str, interface: str | None) -> bool:
    return True


def _cpu_only(metric: str, interface: str | None) -> bool:
    return metric == "cpu_pct"


def ev(id_: str, start: float, end: float, device: str = "r1", kind: str = "k") -> Event:
    return Event(id=id_, device=device, kind=kind, start=start, end=end, affects=_any)


def det(t: float, device: str = "r1", metric: str = "cpu_pct") -> Detection:
    return Detection(device=device, interface=None, metric=metric, opened_at=t)


def score(dets: list[Detection], events: list[Event], **kw: float) -> object:
    args = {"scored_start": 0.0, "scored_end": 10_000.0, "tolerance_s": 60.0, "gap_s": 300.0}
    args.update(kw)
    return score_events(dets, events, **args)


def test_window_boundaries_are_inclusive() -> None:
    events = [ev("a", 100, 200), ev("b", 1000, 1100), ev("c", 2000, 2100)]
    result = score([det(100), det(1160), det(2161)], events)
    assert result.detected_ids == {"a", "b"}  # 2161 is past end + tolerance
    assert result.false_positive_events == 1
    assert result.delays_s == (0.0, 160.0)
    assert result.precision == pytest.approx(2 / 3)
    assert result.recall == pytest.approx(2 / 3)
    assert result.f1 == pytest.approx(2 / 3)


def test_a_detection_before_the_start_is_a_false_alarm() -> None:
    result = score([det(99)], [ev("a", 100, 200)])
    assert (result.detected, result.false_positive_events) == (0, 1)
    assert result.f1 == 0.0
    assert result.delay_median_s is None
    assert result.delay_p95_s is None


def test_bursts_merge_per_device_without_chaining() -> None:
    dets = [det(5000), det(5100), det(5299), det(5300), det(5800), det(5000, device="r2")]
    result = score(dets, [ev("a", 100, 200)])
    # r1: {5000, 5100, 5299} (within 300 s of 5000), {5300}, {5800}; r2: {5000}.
    assert result.false_positive_events == 4


def test_a_flood_of_alarms_is_not_one_event() -> None:
    flood = [det(1000.0 + 60 * i) for i in range(100)]  # every minute for 100 min
    result = score(flood, [ev("a", 100, 200)])
    assert result.false_positive_events == 20  # one per 300 s, not one in total


def test_overlapping_events_are_each_detected_once() -> None:
    events = [ev("a", 100, 400), ev("b", 300, 600)]
    result = score([det(350), det(360), det(500)], events)
    assert result.detected == 2
    assert result.false_positive_events == 0
    assert result.delays_s == (50.0, 250.0)  # 350 is the first hit for both


def test_only_affected_series_and_devices_count() -> None:
    event = Event(id="a", device="r1", kind="k", start=100, end=200, affects=_cpu_only)
    result = score([det(150, metric="mem_used_pct"), det(150, device="r2")], [event])
    assert (result.detected, result.false_positive_events) == (0, 2)


def test_warm_up_events_neither_count_nor_cause_false_alarms() -> None:
    events = [ev("early", 50, 400), ev("late", 1000, 1100)]
    result = score([det(300), det(1050), det(80)], events, scored_start=200)
    assert result.events == 1
    assert result.detected_ids == {"late"}
    assert result.false_positive_events == 0  # 300 is in "early"; 80 precedes scoring


def test_recall_by_kind_and_f1_without_a_kind() -> None:
    events = [ev("a", 100, 200, kind="link"), ev("b", 1000, 1100, kind="cpu")]
    result = score([det(150), det(5000)], events)
    assert result.recall_by_kind == {"cpu": (0, 1), "link": (1, 1)}
    assert result.f1 == pytest.approx(0.5)
    assert result.f1_without("link") == 0.0
    assert result.f1_without("cpu") == pytest.approx(2 * 0.5 * 1.0 / 1.5)


def test_no_events_and_no_detections() -> None:
    result = score([], [])
    assert (result.precision, result.recall, result.f1) == (0.0, 0.0, 0.0)


def test_detections_in_the_tolerance_tail_are_counted_as_late() -> None:
    events = [ev("a", 100, 200, kind="slow"), ev("b", 1000, 1100, kind="slow")]
    result = score([det(150), det(1120)], events)
    assert result.detected == 2
    assert result.late_by_kind == {"slow": 1}  # "b" was caught only after it had ended
