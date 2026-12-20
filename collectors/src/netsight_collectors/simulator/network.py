"""UDP endpoints of the virtual devices: echo responder and syslog sender."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from datetime import datetime

from prometheus_client import Counter

from netsight_common.timeutil import utcnow

ECHO_PACKETS = Counter("netsight_sim_echo_packets_total", "UDP echo requests", ["result"])
SYSLOG_SENT = Counter("netsight_sim_syslog_sent_total", "Syslog messages sent")

LinkQuality = Callable[[], tuple[float, float, float]]
"""Returns ``(loss_pct, rtt_ms, jitter_ms)`` of the device right now."""


class UdpEchoResponder(asyncio.DatagramProtocol):
    """RFC 862 echo that answers after the device's RTT and drops at its loss rate."""

    def __init__(self, quality: LinkQuality, *, seed: int) -> None:
        self._quality = quality
        self._rng = random.Random(seed)  # noqa: S311 - simulation
        self._transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        if not isinstance(transport, asyncio.DatagramTransport):
            msg = "UDP echo needs a datagram transport"
            raise TypeError(msg)
        self._transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str | int, ...]) -> None:
        loss_pct, rtt_ms, jitter_ms = self._quality()
        if self._rng.random() * 100.0 < loss_pct:
            ECHO_PACKETS.labels("dropped").inc()
            return
        delay_ms = max(0.0, rtt_ms + self._rng.gauss(0.0, jitter_ms))
        ECHO_PACKETS.labels("answered").inc()
        transport = self._transport
        if transport is not None:
            asyncio.get_running_loop().call_later(delay_ms / 1000.0, transport.sendto, data, addr)


def format_rfc3164(
    *, facility: int, severity: int, ts: datetime, hostname: str, message: str
) -> bytes:
    """``<PRI>Mmm dd hh:mm:ss HOST MSG`` as sent by Cisco IOS with ``logging host``."""
    stamp = f"{ts:%b} {ts.day:>2} {ts:%H:%M:%S}"
    return f"<{facility * 8 + severity}>{stamp} {hostname} {message}".encode()


def format_rfc5424(
    *, facility: int, severity: int, ts: datetime, hostname: str, app: str, message: str
) -> bytes:
    stamp = ts.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return f"<{facility * 8 + severity}>1 {stamp} {hostname} {app} - - - {message}".encode()


class SyslogSender:
    LOCAL7 = 23

    def __init__(self, host: str, port: int) -> None:
        self._target = (host, port)
        self._transport: asyncio.DatagramTransport | None = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, remote_addr=self._target
        )
        self._transport = transport

    def send(
        self,
        *,
        hostname: str,
        severity: int,
        mnemonic: str,
        text: str,
        rfc5424: bool,
        now: datetime | None = None,
    ) -> None:
        if self._transport is None:
            return
        ts = now or utcnow()
        if rfc5424:
            payload = format_rfc5424(
                facility=self.LOCAL7,
                severity=severity,
                ts=ts,
                hostname=hostname,
                app=mnemonic,
                message=text,
            )
        else:
            payload = format_rfc3164(
                facility=self.LOCAL7,
                severity=severity,
                ts=ts,
                hostname=hostname,
                message=f"%{mnemonic}: {text}",
            )
        self._transport.sendto(payload)
        SYSLOG_SENT.inc()

    def close(self) -> None:
        if self._transport is not None:
            self._transport.close()
