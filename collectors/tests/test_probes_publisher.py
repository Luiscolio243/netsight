from __future__ import annotations

import asyncio
from collections.abc import Sequence

import pytest

from netsight_collectors.agent.config import ProbeConfig
from netsight_collectors.agent.probes import (
    ProbeResult,
    TcpConnectProber,
    UdpEchoProber,
    make_prober,
)
from netsight_collectors.agent.publisher import BufferedPublisher
from netsight_collectors.simulator.network import UdpEchoResponder
from netsight_common.bus import InMemoryBus
from netsight_common.bus.base import BusError


def test_probe_result_statistics() -> None:
    result = ProbeResult(sent=4, rtts_ms=(10.0, 14.0, 12.0))
    assert result.loss_pct == 25.0
    assert result.rtt_ms == 12.0
    assert result.jitter_ms == 3.0  # mean of |14-10| and |12-14|
    assert {s.metric for s in result.samples()} == {
        "probe_loss_pct",
        "probe_rtt_ms",
        "probe_jitter_ms",
    }


def test_total_loss_reports_only_loss() -> None:
    result = ProbeResult(sent=3, rtts_ms=())
    assert result.loss_pct == 100.0
    assert [(s.metric, s.value) for s in result.samples()] == [("probe_loss_pct", 100.0)]


def test_make_prober() -> None:
    assert make_prober("none") is None
    assert isinstance(make_prober("udp_echo"), UdpEchoProber)
    assert isinstance(make_prober("tcp"), TcpConnectProber)


async def _echo_server(port: int, loss_pct: float, rtt_ms: float) -> asyncio.DatagramTransport:
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: UdpEchoResponder(lambda: (loss_pct, rtt_ms, 0.0), seed=1),
        local_addr=("127.0.0.1", port),
    )
    return transport


async def test_udp_echo_against_simulated_device(free_udp_port: int) -> None:
    server = await _echo_server(free_udp_port, loss_pct=0.0, rtt_ms=20.0)
    try:
        config = ProbeConfig(
            method="udp_echo", port=free_udp_port, count=4, interval_s=0.01, timeout_s=1.0
        )
        result = await UdpEchoProber().probe("127.0.0.1", config)
    finally:
        server.close()
    assert result.sent == 4
    assert result.loss_pct == 0.0
    assert result.rtt_ms is not None
    assert 19.0 <= result.rtt_ms < 200.0


async def test_udp_echo_total_loss(free_udp_port: int) -> None:
    server = await _echo_server(free_udp_port, loss_pct=100.0, rtt_ms=1.0)
    try:
        config = ProbeConfig(
            method="udp_echo", port=free_udp_port, count=3, interval_s=0.01, timeout_s=0.2
        )
        result = await UdpEchoProber().probe("127.0.0.1", config)
    finally:
        server.close()
    assert result.loss_pct == 100.0
    assert result.rtt_ms is None


async def test_tcp_connect_probe() -> None:
    server = await asyncio.start_server(lambda _r, w: w.close(), "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        config = ProbeConfig(method="tcp", port=port, count=2, interval_s=0.01, timeout_s=1.0)
        result = await TcpConnectProber().probe("127.0.0.1", config)
    finally:
        server.close()
        await server.wait_closed()
    assert result.loss_pct == 0.0


# --------------------------------------------------------------------------- publisher
class FlakyBus(InMemoryBus):
    def __init__(self, failures: int) -> None:
        super().__init__()
        self.failures = failures

    async def publish_many(self, topic: str, payloads: Sequence[bytes]) -> list[str]:
        if self.failures > 0:
            self.failures -= 1
            raise BusError("broker unavailable")
        return await super().publish_many(topic, payloads)


async def test_publisher_drops_oldest_when_full() -> None:
    bus = InMemoryBus()
    publisher = BufferedPublisher(bus, max_buffer=3)
    for i in range(5):
        publisher.submit("t", str(i).encode())
    assert len(publisher) == 3
    assert publisher.dropped == 2
    assert await publisher.flush_once()
    assert bus.messages("t") == [b"2", b"3", b"4"]


async def test_publisher_requeues_on_failure_in_order() -> None:
    bus = FlakyBus(failures=1)
    publisher = BufferedPublisher(bus, max_buffer=10, max_batch=2)
    for i in range(3):
        publisher.submit("t", str(i).encode())
    assert not await publisher.flush_once()
    assert len(publisher) == 3
    assert await publisher.flush_once()
    assert await publisher.flush_once()
    assert bus.messages("t") == [b"0", b"1", b"2"]


async def test_publisher_run_retries_and_drains_on_stop() -> None:
    bus = FlakyBus(failures=2)
    publisher = BufferedPublisher(bus, retry_initial_s=0.01, retry_max_s=0.02)
    stop = asyncio.Event()
    task = asyncio.create_task(publisher.run(stop))
    publisher.submit("a", b"x")
    publisher.submit("b", b"y")
    for _ in range(100):
        if not len(publisher):
            break
        await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert bus.messages("a") == [b"x"]
    assert bus.messages("b") == [b"y"]


@pytest.mark.parametrize("method", ["tcp", "udp_echo"])
def test_probe_config_requires_port(method: str) -> None:
    with pytest.raises(ValueError, match="port"):
        ProbeConfig(method=method)  # type: ignore[arg-type]
