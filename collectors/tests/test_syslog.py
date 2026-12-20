from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from netsight_collectors.agent.syslog import DeviceResolver, SyslogCollector, parse_syslog
from netsight_collectors.simulator.network import SyslogSender, format_rfc3164, format_rfc5424
from netsight_common.schemas import SyslogBatch, Topic, decode

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def test_rfc5424() -> None:
    raw = (
        "<187>1 2026-12-18T11:59:58.120Z core-rtr-01 LINK-3-UPDOWN 77 ID47 "
        '[origin ip="10.0.0.1"][meta x="a\\]b"] Interface Te0/0/1, changed state to down'
    )
    parsed = parse_syslog(raw, now=NOW)
    assert parsed.format == "rfc5424"
    assert parsed.ts == datetime(2026, 12, 18, 11, 59, 58, 120000, tzinfo=UTC)
    assert (parsed.facility, parsed.severity) == (23, 3)
    assert parsed.hostname == "core-rtr-01"
    assert parsed.app == "LINK-3-UPDOWN"
    assert parsed.message == "Interface Te0/0/1, changed state to down"


def test_rfc5424_with_nil_fields() -> None:
    parsed = parse_syslog("<14>1 - - - - - - plain message", now=NOW)
    assert parsed.format == "rfc5424"
    assert parsed.ts is None
    assert parsed.hostname is None
    assert parsed.app is None
    assert parsed.message == "plain message"


def test_rfc3164() -> None:
    raw = "<13>Dec 18 11:59:00 dist-sw-03 sshd[812]: Accepted publickey for admin"
    parsed = parse_syslog(raw, now=NOW)
    assert parsed.format == "rfc3164"
    assert parsed.ts == datetime(2026, 12, 18, 11, 59, tzinfo=UTC)
    assert (parsed.facility, parsed.severity) == (1, 5)
    assert parsed.hostname == "dist-sw-03"
    assert parsed.app == "sshd"
    assert parsed.message == "Accepted publickey for admin"


def test_rfc3164_from_last_year() -> None:
    january = datetime(2027, 1, 1, 0, 0, 5, tzinfo=UTC)
    parsed = parse_syslog("<13>Dec 31 23:59:59 host app: late", now=january)
    assert parsed.ts == datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC)


def test_cisco_ios_without_hostname() -> None:
    raw = (
        "<189>42: *Dec 18 11:58:01.123 UTC: %LINEPROTO-5-UPDOWN: "
        "Line protocol on Interface Gi1/0/2, changed state to up"
    )
    parsed = parse_syslog(raw, now=NOW)
    assert parsed.format == "cisco"
    assert parsed.ts == datetime(2026, 12, 18, 11, 58, 1, tzinfo=UTC)
    assert parsed.severity == 5
    assert parsed.hostname is None
    assert parsed.app == "LINEPROTO-5-UPDOWN"
    assert parsed.message.startswith("Line protocol on Interface Gi1/0/2")


@pytest.mark.parametrize("raw", ["hello world", "<999>bad priority", "<13>"])
def test_unparseable_messages_are_kept_raw(raw: str) -> None:
    parsed = parse_syslog(raw, now=NOW)
    assert parsed.format == "raw"
    assert parsed.ts is None


def test_simulator_formats_round_trip() -> None:
    bsd = format_rfc3164(
        facility=23, severity=3, ts=NOW, hostname="sw-1", message="%LINK-3-UPDOWN: down"
    )
    parsed = parse_syslog(bsd.decode(), now=NOW)
    assert (parsed.format, parsed.hostname, parsed.app, parsed.ts) == (
        "rfc3164",
        "sw-1",
        "LINK-3-UPDOWN",
        NOW,
    )
    ietf = format_rfc5424(
        facility=23, severity=3, ts=NOW, hostname="r-1", app="SYS-3-CPUHOG", message="busy"
    )
    parsed = parse_syslog(ietf.decode(), now=NOW)
    assert (parsed.format, parsed.hostname, parsed.app, parsed.message, parsed.ts) == (
        "rfc5424",
        "r-1",
        "SYS-3-CPUHOG",
        "busy",
        NOW,
    )


def test_device_resolver() -> None:
    resolver = DeviceResolver(["r1", "r2", "r3"])
    resolver.add_address("10.0.0.1", "r1")
    resolver.add_address("10.0.0.9", "r2")
    resolver.add_address("10.0.0.9", "r3")  # two devices behind one address
    assert resolver.resolve("r2", "10.0.0.1") == "r2"  # hostname wins
    assert resolver.resolve("unknown", "10.0.0.1") == "r1"
    assert resolver.resolve(None, "10.0.0.9") is None  # ambiguous
    assert resolver.resolve(None, "192.0.2.1") is None


async def test_collector_receives_over_udp(free_udp_port: int) -> None:
    submitted: list[tuple[str, bytes]] = []
    collector = SyslogCollector(
        agent_id="edge-1",
        resolver=DeviceResolver(["core-rtr-01"]),
        submit=lambda topic, payload: submitted.append((topic, payload)),
        max_batch=2,
    )
    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        lambda: collector, local_addr=("127.0.0.1", free_udp_port)
    )
    sender = SyslogSender("127.0.0.1", free_udp_port)
    await sender.start()
    try:
        for i in range(3):
            sender.send(
                hostname="core-rtr-01",
                severity=3,
                mnemonic="LINK-3-UPDOWN",
                text=f"message {i}",
                rfc5424=bool(i % 2),
            )
        for _ in range(50):
            if submitted:
                break
            await asyncio.sleep(0.02)
        assert collector.flush() == 1  # the third message was still pending
    finally:
        sender.close()
        transport.close()

    assert [topic for topic, _ in submitted] == [Topic.SYSLOG, Topic.SYSLOG]
    events = [e for _, payload in submitted for e in decode(SyslogBatch, payload).events]
    assert [e.message for e in events] == ["message 0", "message 1", "message 2"]
    assert {e.device for e in events} == {"core-rtr-01"}
    assert {e.source_ip for e in events} == {"127.0.0.1"}
    assert collector.flush() == 0


async def test_sender_waits_for_an_unresolvable_target() -> None:
    sender = SyslogSender("host.invalid", 5514)
    await sender.start()
    try:
        assert not sender.resolved
        sender.send(hostname="r1", severity=3, mnemonic="X", text="dropped", rfc5424=True)
        stop = asyncio.Event()
        task = asyncio.create_task(sender.run(stop, retry_s=0.01))
        await asyncio.sleep(0.05)
        stop.set()
        await task
        assert not sender.resolved
    finally:
        sender.close()
