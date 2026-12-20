from __future__ import annotations

import socket

import pytest


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def free_udp_port() -> int:
    return _free_udp_port()


@pytest.fixture
def snmp_env() -> dict[str, str]:
    return {
        "SNMP_COMMUNITY": "test-community",
        "SNMP_V3_AUTH_KEY": "test-auth-key",
        "SNMP_V3_PRIV_KEY": "test-priv-key",
    }
