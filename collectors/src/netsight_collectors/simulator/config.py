"""Simulator settings from ``SIM_*`` environment variables.

SNMP credentials use the same variable names as the agent (``SNMP_COMMUNITY``,
``SNMP_V3_*``), so both sides of the local stack agree without extra wiring.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class SimSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SIM_", extra="ignore", validate_by_name=True)

    seed: int = 42
    devices: int = Field(default=10, ge=1, le=500)
    interfaces_per_device: int = Field(default=4, ge=1, le=48)

    bind_host: str = "0.0.0.0"
    snmp_base_port: int = 16100
    """Device ``i`` (0-based) answers SNMP on ``snmp_base_port + i + 1``."""
    echo_base_port: int = 17100
    """Device ``i`` answers UDP echo on ``echo_base_port + i + 1``."""
    syslog_target: str = "agent:5514"
    """``host:port`` of the agent's syslog listener; empty disables syslog."""
    control_port: int = 8090
    metrics_port: int = 9102
    tick_s: float = Field(default=1.0, gt=0, le=10)

    faults_per_device_per_day: float = Field(default=6.0, ge=0)
    fault_log: Path | None = Path("/data/faults.jsonl")

    community: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("SNMP_COMMUNITY", "SIM_COMMUNITY")
    )
    v3_user: str = Field(
        default="netsight", validation_alias=AliasChoices("SNMP_V3_USER", "SIM_V3_USER")
    )
    v3_auth_key: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("SNMP_V3_AUTH_KEY", "SIM_V3_AUTH_KEY")
    )
    v3_priv_key: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("SNMP_V3_PRIV_KEY", "SIM_V3_PRIV_KEY")
    )

    bus_url: str = Field(
        default="redis://localhost:6379/0",
        validation_alias=AliasChoices("NETSIGHT_BUS_URL", "SIM_BUS_URL"),
    )
    log_level: str = Field(
        default="INFO", validation_alias=AliasChoices("NETSIGHT_LOG_LEVEL", "SIM_LOG_LEVEL")
    )
    log_json: bool = Field(
        default=True, validation_alias=AliasChoices("NETSIGHT_LOG_JSON", "SIM_LOG_JSON")
    )

    def snmp_port(self, index: int) -> int:
        return self.snmp_base_port + index + 1

    def echo_port(self, index: int) -> int:
        return self.echo_base_port + index + 1
