"""Backend settings, from ``NETSIGHT_*`` environment variables."""

from __future__ import annotations

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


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
