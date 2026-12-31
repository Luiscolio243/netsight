"""Backend settings, from ``NETSIGHT_*`` environment variables."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, BeforeValidator, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def _blank_is_unset(value: object) -> object:
    """Compose passes ``VAR: ${VAR:-}`` as an empty string: treat it as not set."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


OptionalSecret = Annotated[SecretStr | None, BeforeValidator(_blank_is_unset)]
OptionalStr = Annotated[str | None, BeforeValidator(_blank_is_unset)]


def _known_zone(value: str) -> str:
    ZoneInfo(value)  # raises for an unknown zone
    return value


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NETSIGHT_", extra="ignore")

    database_url: SecretStr = SecretStr("postgresql://netsight:netsight@localhost:5432/netsight")
    """libpq-style URL; ``postgresql+asyncpg://`` is accepted as well."""
    db_pool_size: int = Field(default=8, ge=1, le=100)
    db_connect_timeout_s: float = Field(default=60.0, gt=0)
    """How long services wait for the database to come up before giving up."""

    def asyncpg_dsn(self) -> str:
        return self.database_url.get_secret_value().replace(
            "postgresql+asyncpg://", "postgresql://"
        )

    def sqlalchemy_url(self) -> str:
        url = self.asyncpg_dsn()
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)


class WriterSettings(DatabaseSettings):
    bus_url: str = "redis://localhost:6379/0"
    consumer_name: str = Field(default="writer-1", min_length=1)
    batch_size: int = Field(default=500, ge=1, le=10_000)
    """Messages read from the bus per round (each message is one device batch)."""
    metrics_port: int = 9103
    log_level: str = "INFO"
    log_json: bool = True


class DetectorSettings(DatabaseSettings):
    bus_url: str = "redis://localhost:6379/0"
    consumer_name: str = Field(default="detector-1", min_length=1)
    batch_size: int = Field(default=200, ge=1, le=10_000)
    db_pool_size: int = Field(default=4, ge=1, le=100)
    metrics_port: int = 9104
    model_path: Path = Path("/opt/netsight/model/bundle.joblib")
    """Model bundle built into the image by ``netsight-ml train`` (only load your own)."""
    model: Literal["iforest", "stl", "zscore"] = "zscore"
    rewarm_interval_s: float = Field(default=600.0, ge=10)
    """How often series without a baseline (new or with missing history) are retried."""
    refit_delay_s: float = Field(default=120.0, ge=0)
    """Wait after midnight UTC before refitting, so the day's last samples are stored."""
    log_level: str = "INFO"
    log_json: bool = True


class BootstrapSettings(DatabaseSettings):
    """Idempotent setup run by ``netsight-migrate`` after the schema upgrade."""

    bootstrap_admin_user: str = Field(default="admin", min_length=1, max_length=64)
    bootstrap_admin_password: OptionalSecret = None
    """When set and no user of that name exists, an admin account is created. An
    existing account is never modified, so changing this value later has no effect."""
    readonly_db_user: str | None = Field(default=None, pattern=r"^[a-z_][a-z0-9_]{0,62}$")
    readonly_db_password: OptionalSecret = None
    """When both are set, a login role with SELECT on the data tables (not on users)
    is created or its password updated, for Grafana and other read-only tools."""


class ApiSettings(DatabaseSettings):
    bus_url: str = "redis://localhost:6379/0"
    host: str = "0.0.0.0"
    port: int = 8000
    forwarded_allow_ips: str = "127.0.0.1"
    """Proxies trusted for ``X-Forwarded-For`` (the client IP is used by login throttling)."""
    jwt_secret: OptionalSecret = None
    """HMAC key for tokens, at least 32 characters. When unset a random key is generated
    at start-up: fine for one local process, but every restart logs everyone out."""
    access_token_ttl_s: int = Field(default=900, ge=60, le=86_400)
    refresh_token_ttl_s: int = Field(default=7 * 86_400, ge=300, le=90 * 86_400)
    cookie_secure: bool = True
    """Send the refresh cookie over HTTPS only. Disable for plain-HTTP local development."""
    stale_after_s: float = Field(default=120.0, gt=0)
    """A device without an ``snmp_up`` sample for this long is reported as ``stale``."""
    live_queue_size: int = Field(default=1_000, ge=10)
    """Messages buffered per WebSocket client; the oldest are dropped when it is full."""
    login_max_failures: int = Field(default=5, ge=1)
    login_window_s: float = Field(default=300.0, gt=0)
    log_level: str = "INFO"
    log_json: bool = True


class AlerterSettings(DatabaseSettings):
    """Alert rules and notification channels (ADR-0014). A channel whose settings are
    missing is off: its alerts still show in the dashboard, nothing is sent."""

    bus_url: str = "redis://localhost:6379/0"
    consumer_name: str = Field(default="alerter-1", min_length=1)
    batch_size: int = Field(default=100, ge=1, le=10_000)
    db_pool_size: int = Field(default=4, ge=1, le=100)
    metrics_port: int = 9105
    rules_path: Path = Path("/etc/netsight/alerts/rules.yaml")
    dashboard_url: str = "http://localhost:8081"
    """Base of the links in notices."""
    display_timezone: Annotated[str, AfterValidator(_known_zone)] = "America/Mexico_City"
    """Times in notices are shown in this zone."""
    chart_window_s: float = Field(default=3 * 3600.0, ge=600, le=86_400)
    delivery_workers: int = Field(default=4, ge=1, le=64)
    max_attempts: int = Field(default=6, ge=1, le=50)
    retry_base_s: float = Field(default=5.0, gt=0)
    retry_max_s: float = Field(default=600.0, gt=0)
    due_poll_s: float = Field(default=2.0, gt=0)
    """How often pending retries and held "resolved" notices are looked for."""
    sweep_interval_s: float = Field(default=30.0, gt=0)
    sweep_grace_s: float = Field(default=120.0, ge=0)
    """An anomaly that ended this long ago with its alert still open is closed by the
    sweep (its "closed" event never arrived, e.g. after a detector restart)."""
    recover_grace_s: float = Field(default=15.0, ge=0)
    """An anomaly detected this long ago that no alert includes is picked up by the sweep
    (its "opened" event was lost). Until then its event may still be on the way."""
    recover_max_age_s: float = Field(default=3600.0, ge=0)
    """Anomalies detected longer ago than this are not picked up, so that starting after a
    long stop does not send a burst of old news. 0 turns the pick-up off."""

    telegram_bot_token: OptionalSecret = None
    telegram_chat_id: OptionalStr = None
    telegram_api_base: str = "https://api.telegram.org"

    smtp_host: OptionalStr = None
    smtp_port: int = Field(default=587, ge=1, le=65_535)
    smtp_username: OptionalStr = None
    smtp_password: OptionalSecret = None
    smtp_starttls: bool = False
    smtp_tls: bool = False
    email_from: str = "NetSight <alertas@netsight.local>"
    email_to: str = ""
    """Comma-separated recipients."""

    log_level: str = "INFO"
    log_json: bool = True

    @property
    def email_recipients(self) -> list[str]:
        return [a.strip() for a in self.email_to.split(",") if a.strip()]
