"""Reachability probes: ICMP echo, TCP connect time and UDP echo (RFC 862).

UDP echo is what Cisco IP SLA calls ``udp-echo``; the simulator answers it with the
latency and loss of the virtual device, so the whole probe path is exercised locally.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import os
import statistics
import struct
import time
from dataclasses import dataclass
from typing import Protocol

from netsight_collectors.agent.config import ProbeConfig
from netsight_common.metrics import Metric
from netsight_common.schemas import Sample

_PACKET = struct.Struct("!QI")  # nonce, sequence number


@dataclass(frozen=True, slots=True)
class ProbeResult:
    sent: int
    rtts_ms: tuple[float, ...]
    """Round-trip times of the answered probes, in send order."""

    @property
    def received(self) -> int:
        return len(self.rtts_ms)

    @property
    def loss_pct(self) -> float:
        return 100.0 if self.sent == 0 else 100.0 * (self.sent - self.received) / self.sent

    @property
    def rtt_ms(self) -> float | None:
        return statistics.fmean(self.rtts_ms) if self.rtts_ms else None

    @property
    def jitter_ms(self) -> float | None:
        """Mean absolute difference between consecutive RTTs (RFC 3550 style, unsmoothed)."""
        if len(self.rtts_ms) < 2:
            return None
        diffs = [abs(b - a) for a, b in itertools.pairwise(self.rtts_ms)]
        return statistics.fmean(diffs)

    def samples(self) -> list[Sample]:
        samples = [Sample(metric=Metric.PROBE_LOSS_PCT, value=self.loss_pct)]
        if self.rtt_ms is not None:
            samples.append(Sample(metric=Metric.PROBE_RTT_MS, value=self.rtt_ms))
        if self.jitter_ms is not None:
            samples.append(Sample(metric=Metric.PROBE_JITTER_MS, value=self.jitter_ms))
        return samples


def _require_port(config: ProbeConfig) -> int:
    if config.port is None:  # ProbeConfig validation guarantees it for tcp/udp_echo
        msg = f"probe method {config.method!r} requires a port"
        raise ValueError(msg)
    return config.port


class Prober(Protocol):
    async def probe(self, host: str, config: ProbeConfig) -> ProbeResult: ...


class IcmpProber:
    """ICMP echo through unprivileged datagram sockets (``net.ipv4.ping_group_range``)."""

    async def probe(self, host: str, config: ProbeConfig) -> ProbeResult:
        from icmplib import async_ping  # noqa: PLC0415
        from icmplib.exceptions import ICMPLibError  # noqa: PLC0415

        try:
            result = await async_ping(
                host,
                count=config.count,
                interval=config.interval_s,
                timeout=config.timeout_s,
                privileged=False,
            )
        except (ICMPLibError, OSError):
            return ProbeResult(sent=config.count, rtts_ms=())
        return ProbeResult(sent=int(result.packets_sent), rtts_ms=tuple(result.rtts))


class TcpConnectProber:
    """Time to complete the TCP three-way handshake."""

    async def probe(self, host: str, config: ProbeConfig) -> ProbeResult:
        port = _require_port(config)
        rtts: list[float] = []
        for i in range(config.count):
            if i:
                await asyncio.sleep(config.interval_s)
            started = time.perf_counter()
            try:
                _, writer = await asyncio.wait_for(
                    asyncio.open_connection(host, port), timeout=config.timeout_s
                )
            except (OSError, TimeoutError):
                continue
            rtts.append((time.perf_counter() - started) * 1000.0)
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
        return ProbeResult(sent=config.count, rtts_ms=tuple(rtts))


class _EchoClient(asyncio.DatagramProtocol):
    def __init__(self, nonce: int) -> None:
        self.nonce = nonce
        self.sent_at: dict[int, float] = {}
        self.rtts: dict[int, float] = {}
        self.all_answered = asyncio.Event()
        self.expected = 0

    def datagram_received(self, data: bytes, addr: tuple[str | int, ...]) -> None:  # noqa: ARG002
        if len(data) < _PACKET.size:
            return
        nonce, seq = _PACKET.unpack_from(data)
        sent = self.sent_at.get(seq)
        if nonce != self.nonce or sent is None or seq in self.rtts:
            return
        self.rtts[seq] = (time.perf_counter() - sent) * 1000.0
        if len(self.rtts) >= self.expected:
            self.all_answered.set()

    def error_received(self, exc: Exception) -> None:  # noqa: ARG002 - e.g. port unreachable
        return


class UdpEchoProber:
    async def probe(self, host: str, config: ProbeConfig) -> ProbeResult:
        port = _require_port(config)
        loop = asyncio.get_running_loop()
        client = _EchoClient(nonce=int.from_bytes(os.urandom(8), "big"))
        client.expected = config.count
        try:
            transport, _ = await loop.create_datagram_endpoint(
                lambda: client, remote_addr=(host, port)
            )
        except OSError:
            return ProbeResult(sent=config.count, rtts_ms=())
        try:
            for seq in range(config.count):
                if seq:
                    await asyncio.sleep(config.interval_s)
                client.sent_at[seq] = time.perf_counter()
                transport.sendto(_PACKET.pack(client.nonce, seq))
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(client.all_answered.wait(), timeout=config.timeout_s)
        finally:
            transport.close()
        rtts = tuple(client.rtts[seq] for seq in sorted(client.rtts))
        return ProbeResult(sent=config.count, rtts_ms=rtts)


def make_prober(method: str) -> Prober | None:
    """Prober for a ``ProbeConfig.method`` (``None`` when probing is disabled)."""
    probers: dict[str, type[IcmpProber | TcpConnectProber | UdpEchoProber]] = {
        "icmp": IcmpProber,
        "tcp": TcpConnectProber,
        "udp_echo": UdpEchoProber,
    }
    prober = probers.get(method)
    return prober() if prober is not None else None
