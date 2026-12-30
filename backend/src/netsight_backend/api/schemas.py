"""Request and response models of the REST API (the OpenAPI schema is generated from them)."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from netsight_backend.auth.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH

Severity = Literal["info", "warning", "critical"]
Role = Literal["admin", "viewer"]
DeviceStatus = Literal["up", "down", "stale"]
Resolution = Literal["raw", "5m", "1h"]

_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _normalise_username(value: str) -> str:
    username = value.strip().lower()
    if not _USERNAME.fullmatch(username):
        msg = "1-64 characters: letters, digits, '.', '_' or '-', starting with a letter or digit"
        raise ValueError(msg)
    return username


Username = Annotated[str, AfterValidator(_normalise_username)]
Password = Annotated[
    str, StringConstraints(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)
]


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None = Field(
        description="Pass as `cursor` to get the next page; null on the last page."
    )


# --------------------------------------------------------------------------- auth / users
class LoginRequest(BaseModel):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=MAX_PASSWORD_LENGTH)]


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - OAuth 2 token type, not a secret
    expires_in: int = Field(description="Seconds until the access token expires.")


class UserOut(_Out):
    id: int
    username: str
    role: Role
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None


class UserCreate(BaseModel):
    username: Username
    password: Password
    role: Role = "viewer"


class UserUpdate(BaseModel):
    role: Role | None = None
    is_active: bool | None = None
    password: Password | None = None


class PasswordChange(BaseModel):
    current_password: Annotated[str, StringConstraints(max_length=MAX_PASSWORD_LENGTH)]
    new_password: Password


# --------------------------------------------------------------------------- devices
class DeviceSummary(BaseModel):
    name: str
    address: str | None
    sys_name: str | None
    status: DeviceStatus
    polled_at: datetime | None = Field(description="Time of the latest `snmp_up` sample.")
    last_seen: datetime
    cpu_pct: float | None
    mem_used_pct: float | None
    rtt_ms: float | None
    loss_pct: float | None
    interfaces_up: int
    interfaces_total: int
    open_anomalies: int


class InterfaceOut(BaseModel):
    name: str
    if_index: int | None
    description: str | None
    speed_bps: int | None
    oper_up: bool | None
    in_bps: float | None
    out_bps: float | None
    in_util_pct: float | None
    out_util_pct: float | None


class DeviceDetail(DeviceSummary):
    sys_descr: str | None
    agent: str | None
    first_seen: datetime
    uptime_s: float | None
    interfaces: list[InterfaceOut]


class SeriesOut(BaseModel):
    metric: str
    interface: str | None
    unit: str
    t: list[int] = Field(description="Timestamps, epoch milliseconds (bucket start).")
    v: list[float] = Field(description="Value (raw) or bucket average.")
    min: list[float] | None = Field(description="Bucket minimum; null for raw data.")
    max: list[float] | None = Field(description="Bucket maximum; null for raw data.")


class MetricsResponse(BaseModel):
    device: str
    resolution: Resolution
    start: datetime
    end: datetime
    series: list[SeriesOut]


class MetricInfo(BaseModel):
    name: str
    unit: str
    scope: Literal["device", "interface"]


# --------------------------------------------------------------------------- events
class AnomalyOut(BaseModel):
    id: int
    device: str
    interface: str | None
    metric: str | None
    kind: str | None
    source: str
    severity: Severity
    score: float | None
    started_at: datetime
    ended_at: datetime | None
    detected_at: datetime
    summary: str
    details: dict[str, Any]


class DeliveryOut(BaseModel):
    """One notice of an alert on one channel."""

    id: int
    kind: Literal["fired", "escalated", "reopened", "resolved"]
    channel: Literal["telegram", "email"]
    status: Literal["pending", "sent", "failed", "cancelled"]
    attempts: int
    created_at: datetime
    notified_at: datetime | None
    latency_s: float | None
    """From the anomalous sample entering the pipeline to the channel accepting it."""
    error: str | None


class AlertOut(BaseModel):
    id: int
    anomaly_id: int | None
    device: str | None
    interface: str | None
    metric: str | None
    kind: str | None
    rule: str
    severity: Severity
    status: Literal["firing", "resolved"]
    title: str
    message: str
    occurrences: int
    """Anomalies grouped into this alert (a flapping link reopens the same one)."""
    channels: list[str]
    fired_at: datetime
    resolved_at: datetime | None
    deliveries: list[DeliveryOut]


class SyslogOut(BaseModel):
    event_id: uuid.UUID
    ts: datetime
    received_at: datetime
    device: str | None
    source_ip: str
    facility: int | None
    severity: int | None
    hostname: str | None
    app: str | None
    message: str


class Health(BaseModel):
    status: Literal["ok", "degraded"]
    database: bool
    bus: bool
