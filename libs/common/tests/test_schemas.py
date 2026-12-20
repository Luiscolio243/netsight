from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from netsight_common.schemas import (
    MetricBatch,
    Sample,
    SyslogBatch,
    SyslogEvent,
    Topic,
    dead_letter_topic,
    decode,
    encode,
)

TS = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def _batch(**overrides: object) -> MetricBatch:
    fields: dict[str, object] = {
        "device": "core-rtr-01",
        "ts": TS,
        "source": "snmp",
        "agent": "edge-01",
        "samples": (Sample(metric="cpu_pct", value=12.5),),
    }
    fields.update(overrides)
    return MetricBatch.model_validate(fields)


def test_metric_batch_roundtrip() -> None:
    batch = _batch(
        samples=(
            Sample(metric="if_in_bps", value=1e9, interface="Gi1/0/1"),
            Sample(metric="cpu_pct", value=12.5),
        )
    )
    assert decode(MetricBatch, encode(batch)) == batch


def test_timestamps_are_normalised_to_utc() -> None:
    local = datetime(2026, 12, 18, 6, 0, tzinfo=timezone(timedelta(hours=-6)))
    assert _batch(ts=local).ts == TS
    assert _batch(ts=local).ts.tzinfo == UTC


def test_naive_timestamps_are_rejected() -> None:
    with pytest.raises(ValidationError, match="naive datetime"):
        _batch(ts=datetime(2026, 12, 18, 12, 0))  # noqa: DTZ001


@pytest.mark.parametrize("metric", ["CPU", "1cpu", "cpu-pct", "", "x" * 64])
def test_invalid_metric_names_are_rejected(metric: str) -> None:
    with pytest.raises(ValidationError):
        Sample(metric=metric, value=1.0)


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_values_are_rejected(value: float) -> None:
    with pytest.raises(ValidationError):
        Sample(metric="cpu_pct", value=value)


def test_batch_needs_at_least_one_sample() -> None:
    with pytest.raises(ValidationError):
        _batch(samples=())


def test_unknown_fields_are_rejected() -> None:
    payload = encode(_batch()).replace(b'"agent"', b'"extra":1,"agent"')
    with pytest.raises(ValidationError):
        decode(MetricBatch, payload)


def test_syslog_event_ranges() -> None:
    event = SyslogEvent(ts=TS, received_at=TS, source_ip="10.0.0.1", severity=3, message="x")
    batch = SyslogBatch(agent="a", events=(event,))
    assert decode(SyslogBatch, encode(batch)).events[0].event_id == event.event_id
    with pytest.raises(ValidationError):
        SyslogEvent(ts=TS, received_at=TS, source_ip="10.0.0.1", severity=8, message="x")


def test_dead_letter_topic_name() -> None:
    assert dead_letter_topic(Topic.METRICS) == "metrics.v1.dlq"
