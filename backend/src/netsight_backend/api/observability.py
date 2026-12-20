"""Prometheus metrics of the API."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from fastapi import Request, Response
from prometheus_client import Counter, Gauge, Histogram

_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 10.0)

REQUEST_SECONDS = Histogram(
    "netsight_api_request_duration_seconds",
    "HTTP request handling time",
    ["method", "route", "status"],
    buckets=_BUCKETS,
)
WS_CLIENTS = Gauge("netsight_api_ws_clients", "Open live WebSocket connections")
WS_PUSH_LATENCY = Histogram(
    "netsight_api_ws_push_latency_seconds",
    "From a message entering the bus (broker clock) to its delivery to a WebSocket",
    buckets=(0.005, 0.01, 0.02, 0.035, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 1.0, 2.0, 5.0),
)
WS_DROPPED = Counter(
    "netsight_api_ws_dropped_total", "Live messages dropped because a client was too slow"
)
LIVE_MESSAGES = Counter(
    "netsight_api_live_messages_total", "Messages read from the bus by the live hub"
)


def route_template(scope: Mapping[str, Any]) -> str:
    """Path template of the matched route, e.g. ``/api/v1/devices/{name}/metrics``.

    Included routers keep their routes' paths relative to the router, so the prefix is
    recovered from the request path: it is what precedes the rendered route path.
    """
    route = scope.get("route")
    template = getattr(route, "path", None)
    if not isinstance(template, str):
        return "unmatched"
    path = str(scope.get("path", ""))
    try:
        rendered = template.format(**{k: str(v) for k, v in scope.get("path_params", {}).items()})
    except (KeyError, IndexError, ValueError):
        return template
    if rendered and path.endswith(rendered):
        return path[: len(path) - len(rendered)] + template
    return template


async def record_request(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """HTTP middleware: request duration by route template (not raw path, to bound labels)."""
    start = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        REQUEST_SECONDS.labels(
            request.method, route_template(request.scope), str(status_code)
        ).observe(time.perf_counter() - start)
