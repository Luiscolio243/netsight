"""Versioned message schemas carried by the message bus.

The topic name carries the schema version (``metrics.v1``). A breaking change creates a
new topic; additive, optional fields may be added to an existing version.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from netsight_common.timeutil import to_utc, utcnow


class Topic(StrEnum):
    METRICS = "metrics.v1"
    INVENTORY = "inventory.v1"
    SYSLOG = "syslog.v1"
    ANOMALIES = "anomalies.v1"


def dead_letter_topic(topic: str) -> str:
    return f"{topic}.dlq"


UtcDatetime = Annotated[datetime, AfterValidator(to_utc)]
"""Aware datetime normalised to UTC; naive values are rejected."""

DeviceName = Annotated[str, StringConstraints(min_length=1, max_length=128, strip_whitespace=True)]
InterfaceName = Annotated[str, StringConstraints(min_length=1, max_length=128)]
MetricName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,62}$")]


class _Message(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Sample(_Message):
    """One value of one series at the batch timestamp."""

    metric: MetricName
    value: float = Field(allow_inf_nan=False)
    interface: InterfaceName | None = None


class MetricBatch(_Message):
    """All samples read from one device in one poll (or one probe run)."""

    device: DeviceName
    ts: UtcDatetime
    source: Literal["snmp", "probe", "sim"]
    agent: str = Field(min_length=1, max_length=128)
    samples: tuple[Sample, ...] = Field(min_length=1)


class InterfaceInfo(_Message):
    name: InterfaceName
    index: int | None = None
    description: str | None = Field(default=None, max_length=255)
    speed_bps: int | None = Field(default=None, ge=0)


class DeviceInventory(_Message):
    """Slow-changing device facts discovered by the agent (SNMP system group, ifXTable)."""

    device: DeviceName
    ts: UtcDatetime
    agent: str = Field(min_length=1, max_length=128)
    address: str | None = Field(default=None, max_length=255)
    sys_name: str | None = Field(default=None, max_length=255)
    sys_descr: str | None = Field(default=None, max_length=1024)
    interfaces: tuple[InterfaceInfo, ...] = ()


class SyslogEvent(_Message):
    event_id: UUID = Field(default_factory=uuid4)
    ts: UtcDatetime
    received_at: UtcDatetime
    source_ip: str = Field(max_length=64)
    device: DeviceName | None = None
    facility: int | None = Field(default=None, ge=0, le=23)
    severity: int | None = Field(default=None, ge=0, le=7)
    hostname: str | None = Field(default=None, max_length=255)
    app: str | None = Field(default=None, max_length=128)
    message: str = Field(max_length=8192)


class SyslogBatch(_Message):
    agent: str = Field(min_length=1, max_length=128)
    events: tuple[SyslogEvent, ...] = Field(min_length=1)


class AnomalyEvent(_Message):
    """An anomaly the online detector opened or closed (``anomalies.v1``)."""

    event: Literal["opened", "closed"]
    anomaly_id: int = Field(ge=1)
    """Row id in the ``anomalies`` table."""
    device: DeviceName
    interface: InterfaceName | None = None
    metric: MetricName
    kind: str = Field(min_length=1, max_length=64)
    severity: Literal["info", "warning", "critical"]
    score: float = Field(allow_inf_nan=False)
    """Peak rarity so far: -log10 of how often normal data scores this high."""
    value: float = Field(allow_inf_nan=False)
    expected: float = Field(allow_inf_nan=False)
    started_at: UtcDatetime
    ended_at: UtcDatetime | None = None
    detected_at: UtcDatetime
    sample_ingested_at: UtcDatetime
    """When the sample that opened (or closed) the anomaly entered the pipeline: the
    start of the alert-latency measurement."""
    summary: str = Field(max_length=1024)


class DeadLetter(_Message):
    """Envelope for messages a consumer gave up on."""

    topic: str
    group: str
    message_id: str
    attempt: int
    reason: str = Field(max_length=2048)
    payload: str
    dead_lettered_at: UtcDatetime = Field(default_factory=utcnow)


def encode(message: BaseModel) -> bytes:
    return message.model_dump_json().encode()


def decode[M: BaseModel](model_type: type[M], payload: bytes) -> M:
    return model_type.model_validate_json(payload)
