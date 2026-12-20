from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from netsight_collectors.agent.config import (
    ConfigError,
    SnmpConfig,
    load_config,
    parse_config,
    resolve_snmp_secrets,
)


def _raw(**overrides: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "agent_id": "edge-01",
        "defaults": {
            "snmp": {"version": "2c", "timeout_s": 3},
            "intervals": {"snmp_s": 60},
        },
        "devices": [
            {"name": "r1", "address": "10.0.0.1"},
            {
                "name": "r2",
                "address": "10.0.0.2",
                "snmp": {
                    "version": "3",
                    "user": "monitor",
                    "auth_key_env": "AUTH",
                    "priv_key_env": "PRIV",
                },
                "probe": {"method": "tcp", "port": 22},
                "interfaces": ["Gi0/1"],
            },
        ],
    }
    raw.update(overrides)
    return raw


def test_defaults_are_merged_into_every_device() -> None:
    config = parse_config(_raw())
    r1, r2 = config.devices
    assert r1.snmp.timeout_s == r2.snmp.timeout_s == 3
    assert r1.intervals.snmp_s == r2.intervals.snmp_s == 60
    assert r1.snmp.version == "2c"
    assert r2.snmp.version == "3"
    assert r2.probe.method == "tcp"
    assert r1.probe.method == "icmp"
    assert r2.interfaces == ("Gi0/1",)
    assert config.syslog.port == 5514


def test_snmpv3_requires_user_and_keys() -> None:
    with pytest.raises(ValueError, match="requires 'user'"):
        SnmpConfig(version="3", auth_key_env="A")
    with pytest.raises(ValueError, match="priv_key_env"):
        SnmpConfig(version="3", user="u", auth_key_env="A")
    assert SnmpConfig(version="3", user="u", auth_key_env="A", priv_protocol="none")


def test_probe_port_is_required_for_tcp_and_udp() -> None:
    raw = _raw(devices=[{"name": "x", "address": "h", "probe": {"method": "udp_echo"}}])
    with pytest.raises(ConfigError, match="requires 'port'"):
        parse_config(raw)


def test_duplicate_device_names_are_rejected() -> None:
    raw = _raw(devices=[{"name": "x", "address": "a"}, {"name": "x", "address": "b"}])
    with pytest.raises(ConfigError, match="duplicate device names: x"):
        parse_config(raw)


def test_unknown_keys_are_rejected() -> None:
    raw = _raw(devices=[{"name": "x", "address": "a", "comunity": "typo"}])
    with pytest.raises(ConfigError):
        parse_config(raw)


def test_secrets_are_resolved_from_the_environment() -> None:
    config = parse_config(_raw())
    v2 = resolve_snmp_secrets(config.devices[0].snmp, {"SNMP_COMMUNITY": "s3cret-community"})
    assert v2.community is not None
    assert v2.community.get_secret_value() == "s3cret-community"
    assert "s3cret" not in repr(v2)
    v3 = resolve_snmp_secrets(config.devices[1].snmp, {"AUTH": "a" * 8, "PRIV": "p" * 8})
    assert v3.auth_key is not None
    assert v3.priv_key is not None
    with pytest.raises(ConfigError, match="'PRIV'"):
        resolve_snmp_secrets(config.devices[1].snmp, {"AUTH": "a" * 8})


def test_load_config_from_yaml(tmp_path: Path) -> None:
    path = tmp_path / "agent.yaml"
    path.write_text(
        "agent_id: edge-01\n"
        "devices:\n"
        "  - name: sw1\n"
        "    address: 192.0.2.10\n"
        "    probe: {method: none}\n",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.devices[0].name == "sw1"
    assert config.devices[0].probe.method == "none"


@pytest.mark.parametrize("content", ["- just\n- a list\n", "agent_id: [unclosed\n"])
def test_load_config_rejects_bad_yaml(tmp_path: Path, content: str) -> None:
    path = tmp_path / "agent.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_load_config_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(tmp_path / "missing.yaml")
