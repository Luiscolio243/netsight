"""UDP syslog listener: parse RFC 5424, RFC 3164 and Cisco IOS messages and publish them.

Syslog only adds context to alerts (no anomaly detection on text), so parsing is
best-effort: anything unparseable is still stored with its raw text.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import structlog
from prometheus_client import Counter

from netsight_common.runtime import sleep_or_stop
from netsight_common.schemas import SyslogBatch, SyslogEvent, Topic, encode
from netsight_common.timeutil import utcnow

log = structlog.stdlib.get_logger(__name__)

RECEIVED = Counter("netsight_agent_syslog_received_total", "Syslog datagrams received", ["format"])

MAX_MESSAGE_CHARS = 8192

_MONTHS = {
    m: i
    for i, m in enumerate(
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1
    )
}
_PRI = re.compile(r"^<(\d{1,3})>")
_RFC5424 = re.compile(
    r"^1 (?P<ts>\S+) (?P<host>\S+) (?P<app>\S+) (?P<procid>\S+) (?P<msgid>\S+) ?(?P<rest>.*)$",
    re.S,
)
_BSD_TS = (
    r"(?P<mon>[A-Z][a-z]{2}) +(?P<day>\d{1,2}) (?:(?P<year>\d{4}) )?"
    r"(?P<hms>\d{2}:\d{2}:\d{2})(?:\.\d+)?"
)
_RFC3164 = re.compile(rf"^{_BSD_TS} (?P<host>[^\s:]+) (?P<rest>.*)$", re.S)
_CISCO = re.compile(
    rf"^(?:\d+: )?(?:[^\s:]+: )?[*.]?{_BSD_TS}(?: [A-Z]{{3,4}})?: (?P<rest>.*)$", re.S
)
_TAG = re.compile(r"^%?(?P<tag>[A-Za-z0-9_./-]{1,64})(?:\[(?P<pid>[^\]]*)\])?: ?(?P<msg>.*)$", re.S)


@dataclass(frozen=True, slots=True)
class ParsedSyslog:
    format: str
    ts: datetime | None
    facility: int | None
    severity: int | None
    hostname: str | None
    app: str | None
    message: str


def _bsd_timestamp(match: re.Match[str], now: datetime) -> datetime | None:
    month = _MONTHS.get(match["mon"])
    if month is None:
        return None
    hour, minute, second = (int(x) for x in match["hms"].split(":"))
    year = int(match["year"]) if match["year"] else now.year
    try:
        ts = datetime(year, month, int(match["day"]), hour, minute, second, tzinfo=UTC)
    except ValueError:
        return None
    if not match["year"] and ts > now + timedelta(days=1):  # December message read in January
        ts = ts.replace(year=year - 1)
    return ts


def _split_tag(rest: str) -> tuple[str | None, str]:
    match = _TAG.match(rest)
    if match is None:
        return None, rest
    return match["tag"], match["msg"]


def _strip_structured_data(rest: str) -> str:
    if rest.startswith("-"):
        return rest[1:].lstrip(" ")
    i, depth, escaped = 0, 0, False
    while i < len(rest):
        char = rest[i]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0 and (i + 1 == len(rest) or rest[i + 1] != "["):
                return rest[i + 1 :].lstrip(" ")
        i += 1
    return rest


def parse_syslog(raw: str, *, now: datetime | None = None) -> ParsedSyslog:
    now = now or utcnow()
    text = raw.rstrip("\r\n\x00")
    pri = _PRI.match(text)
    facility = severity = None
    if pri and int(pri.group(1)) <= 191:
        value = int(pri.group(1))
        facility, severity = divmod(value, 8)
        text = text[pri.end() :]

    if match := _RFC5424.match(text):
        try:
            ts = None if match["ts"] == "-" else datetime.fromisoformat(match["ts"]).astimezone(UTC)
        except ValueError:
            ts = None
        message = _strip_structured_data(match["rest"]).removeprefix("\ufeff")
        return ParsedSyslog(
            format="rfc5424",
            ts=ts,
            facility=facility,
            severity=severity,
            hostname=None if match["host"] == "-" else match["host"],
            app=None if match["app"] == "-" else match["app"],
            message=message[:MAX_MESSAGE_CHARS],
        )
    if match := _CISCO.match(text):
        app, message = _split_tag(match["rest"])
        if app is not None and match["rest"].startswith("%"):
            return ParsedSyslog(
                format="cisco",
                ts=_bsd_timestamp(match, now),
                facility=facility,
                severity=severity,
                hostname=None,
                app=app,
                message=message[:MAX_MESSAGE_CHARS],
            )
    if match := _RFC3164.match(text):
        app, message = _split_tag(match["rest"])
        return ParsedSyslog(
            format="rfc3164",
            ts=_bsd_timestamp(match, now),
            facility=facility,
            severity=severity,
            hostname=match["host"],
            app=app,
            message=message[:MAX_MESSAGE_CHARS],
        )
    return ParsedSyslog(
        format="raw",
        ts=None,
        facility=facility,
        severity=severity,
        hostname=None,
        app=None,
        message=text[:MAX_MESSAGE_CHARS],
    )


class DeviceResolver:
    """Maps a message to a configured device: by hostname first, then by source IP."""

    def __init__(self, names: Iterable[str], addresses: dict[str, set[str]] | None = None) -> None:
        self._names = set(names)
        self._by_ip = addresses or {}

    def add_address(self, ip: str, device: str) -> None:
        self._by_ip.setdefault(ip, set()).add(device)

    def resolve(self, hostname: str | None, source_ip: str) -> str | None:
        if hostname and hostname in self._names:
            return hostname
        candidates = self._by_ip.get(source_ip, set())
        return next(iter(candidates)) if len(candidates) == 1 else None


Submit = Callable[[str, bytes], None]


class SyslogCollector(asyncio.DatagramProtocol):
    """Receives datagrams, parses them and publishes :class:`SyslogBatch` messages."""

    def __init__(
        self,
        *,
        agent_id: str,
        resolver: DeviceResolver,
        submit: Submit,
        max_batch: int = 200,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._agent_id = agent_id
        self._resolver = resolver
        self._submit = submit
        self._max_batch = max_batch
        self._now = now
        self._pending: list[SyslogEvent] = []

    def datagram_received(self, data: bytes, addr: tuple[str | int, ...]) -> None:
        received_at = self._now()
        source_ip = str(addr[0])
        parsed = parse_syslog(data.decode("utf-8", errors="replace"), now=received_at)
        RECEIVED.labels(parsed.format).inc()
        self._pending.append(
            SyslogEvent(
                ts=parsed.ts or received_at,
                received_at=received_at,
                source_ip=source_ip,
                device=self._resolver.resolve(parsed.hostname, source_ip),
                facility=parsed.facility,
                severity=parsed.severity,
                hostname=parsed.hostname,
                app=parsed.app,
                message=parsed.message,
            )
        )
        if len(self._pending) >= self._max_batch:
            self.flush()

    def flush(self) -> int:
        if not self._pending:
            return 0
        events, self._pending = self._pending, []
        self._submit(Topic.SYSLOG, encode(SyslogBatch(agent=self._agent_id, events=tuple(events))))
        return len(events)

    async def run_flusher(self, interval_s: float, stop: asyncio.Event) -> None:
        while not await sleep_or_stop(stop, interval_s):
            self.flush()
        self.flush()
