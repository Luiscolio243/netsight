"""Prometheus exposition for every service."""

from __future__ import annotations

from prometheus_client import Info, start_http_server

BUILD_INFO = Info("netsight_build", "NetSight component and version")


def start_metrics_server(port: int, *, component: str, version: str = "0.1.0") -> None:
    """Serve ``/metrics`` on ``port`` from a background thread (0 disables it)."""
    BUILD_INFO.info({"component": component, "version": version})
    if port > 0:
        start_http_server(port)
