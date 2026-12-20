"""Agent configuration: one YAML file plus environment variables.

The YAML lists devices and how to reach them. Secrets never live in the YAML: SNMP
communities and keys are referenced by environment variable name (``*_env`` fields)
and resolved at startup.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigError(Exception):
    """The agent configuration is invalid or incomplete."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


AuthProtocol = Literal["md5", "sha", "sha224", "sha256", "sha384", "sha512"]
PrivProtocol = Literal["none", "des", "aes", "aes192", "aes256"]


class SnmpConfig(_Strict):
    version: Literal["2c", "3"] = "2c"
    port: int = Field(default=161, ge=1, le=65535)
    timeout_s: float = Field(default=2.0, gt=0, le=30)
    retries: int = Field(default=1, ge=0, le=5)
    max_repetitions: int = Field(default=25, ge=1, le=100)
    community_env: str = "SNMP_COMMUNITY"
    user: str | None = None
    auth_protocol: AuthProtocol = "sha"
    auth_key_env: str | None = None
    priv_protocol: PrivProtocol = "aes"
    priv_key_env: str | None = None
    context_name: str = ""

    @model_validator(mode="after")
    def _v3_requires_user_and_keys(self) -> Self:
        if self.version == "3":
            if not self.user or not self.auth_key_env:
                msg = "SNMPv3 requires 'user' and 'auth_key_env'"
                raise ValueError(msg)
            if self.priv_protocol != "none" and not self.priv_key_env:
                msg = "SNMPv3 with privacy requires 'priv_key_env'"
                raise ValueError(msg)
        return self


class ProbeConfig(_Strict):
    method: Literal["icmp", "tcp", "udp_echo", "none"] = "icmp"
    port: int | None = Field(default=None, ge=1, le=65535)
    count: int = Field(default=5, ge=1, le=50)
    interval_s: float = Field(default=0.2, ge=0.0, le=5.0)
    timeout_s: float = Field(default=1.0, gt=0, le=10)

    @model_validator(mode="after")
    def _port_for_tcp_and_udp(self) -> Self:
        if self.method in {"tcp", "udp_echo"} and self.port is None:
            msg = f"probe method {self.method!r} requires 'port'"
            raise ValueError(msg)
        return self


class Intervals(_Strict):
    snmp_s: float = Field(default=30.0, ge=1.0)
    probe_s: float = Field(default=10.0, ge=1.0)
    inventory_s: float = Field(default=600.0, ge=30.0)


class DeviceConfig(_Strict):
    name: str = Field(min_length=1, max_length=128)
    address: str = Field(min_length=1)
    enabled: bool = True
    snmp: SnmpConfig = SnmpConfig()
    probe: ProbeConfig = ProbeConfig()
    intervals: Intervals = Intervals()
    interfaces: tuple[str, ...] | None = None
    """Only poll these interface names (``ifName``); all interfaces when omitted."""


class SyslogConfig(_Strict):
    enabled: bool = True
    host: str = "0.0.0.0"
    port: int = Field(default=5514, ge=1, le=65535)
    max_batch: int = Field(default=200, ge=1, le=5000)
    flush_s: float = Field(default=0.5, gt=0, le=10)


class AgentConfig(_Strict):
    agent_id: str = Field(min_length=1, max_length=128)
    devices: tuple[DeviceConfig, ...] = ()
    syslog: SyslogConfig = SyslogConfig()
    max_concurrent_polls: int = Field(default=32, ge=1, le=1024)
    buffer_size: int = Field(default=20_000, ge=100)

    @model_validator(mode="after")
    def _unique_device_names(self) -> Self:
        names = [d.name for d in self.devices]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            msg = f"duplicate device names: {', '.join(duplicates)}"
            raise ValueError(msg)
        return self


class AgentSettings(BaseSettings):
    """Process-level settings from ``NETSIGHT_*`` environment variables."""

    model_config = SettingsConfigDict(env_prefix="NETSIGHT_", extra="ignore")

    config_path: Path = Path("/etc/netsight/agent.yaml")
    bus_url: str = "redis://localhost:6379/0"
    log_level: str = "INFO"
    log_json: bool = True
    metrics_port: int = 9101


def _deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(dict(base))
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def parse_config(raw: Mapping[str, Any]) -> AgentConfig:
    """Validate a config mapping, applying ``defaults`` to every device."""
    data = dict(raw)
    defaults = data.pop("defaults", None) or {}
    if not isinstance(defaults, Mapping):
        msg = "'defaults' must be a mapping"
        raise ConfigError(msg)
    devices = data.get("devices") or []
    if not isinstance(devices, list):
        msg = "'devices' must be a list"
        raise ConfigError(msg)
    data["devices"] = [_deep_merge(defaults, device) for device in devices]
    try:
        return AgentConfig.model_validate(data)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def load_config(path: Path) -> AgentConfig:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        msg = f"cannot read agent config {path}: {exc}"
        raise ConfigError(msg) from exc
    if not isinstance(raw, Mapping):
        msg = f"agent config {path} must be a YAML mapping"
        raise ConfigError(msg)
    return parse_config(raw)


class SnmpSecrets(_Strict):
    community: SecretStr | None = None
    auth_key: SecretStr | None = None
    priv_key: SecretStr | None = None


def resolve_snmp_secrets(snmp: SnmpConfig, env: Mapping[str, str]) -> SnmpSecrets:
    """Read the SNMP secrets named in the config from ``env``."""

    def required(var: str | None) -> SecretStr:
        if var is None or not env.get(var):
            msg = f"environment variable {var!r} with an SNMP secret is not set"
            raise ConfigError(msg)
        return SecretStr(env[var])

    if snmp.version == "2c":
        return SnmpSecrets(community=required(snmp.community_env))
    return SnmpSecrets(
        auth_key=required(snmp.auth_key_env),
        priv_key=required(snmp.priv_key_env) if snmp.priv_protocol != "none" else None,
    )
