"""Small asyncio helpers shared by every long-running service."""

from __future__ import annotations

import asyncio
import contextlib
import signal
from collections.abc import Awaitable, Callable

import structlog

log = structlog.stdlib.get_logger(__name__)


def install_signal_handlers(stop: asyncio.Event) -> None:
    """Set ``stop`` on SIGTERM/SIGINT (no-op where the loop cannot handle signals)."""
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)


async def sleep_or_stop(stop: asyncio.Event, seconds: float) -> bool:
    """Sleep up to ``seconds``; return ``True`` if ``stop`` was set meanwhile."""
    if seconds <= 0:
        return stop.is_set()
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    return stop.is_set()


async def run_every(
    interval_s: float,
    job: Callable[[], Awaitable[None]],
    stop: asyncio.Event,
    *,
    offset_s: float = 0.0,
    name: str = "job",
) -> None:
    """Run ``job`` on a fixed schedule until ``stop``; failures are logged, not fatal.

    Runs that take longer than the interval skip the missed slots instead of piling up.
    """
    loop = asyncio.get_running_loop()
    if await sleep_or_stop(stop, offset_s):
        return
    next_run = loop.time()
    while not stop.is_set():
        try:
            await job()
        except Exception:
            log.exception("periodic_job_failed", job=name)
        next_run += interval_s
        now = loop.time()
        next_run = max(next_run, now)
        if await sleep_or_stop(stop, next_run - now):
            return
