"""A real SNMP agent (v2c and v3) for each virtual device, backed by a value snapshot.

pysnmp's command responders call ``read_variables`` / ``read_next_variables`` on the
MIB instrumentation of the request's context. :class:`SnapshotMib` implements those two
calls over a sorted dictionary that the simulator refreshes every tick, so GET, GETNEXT
and GETBULK all work without MIB files.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from netsight_common.synth import DeviceSpec, DeviceState

type Oid = tuple[int, ...]

SYS_OBJECT_ID_ROUTER: Oid = (1, 3, 6, 1, 4, 1, 99999, 1, 1)
SYS_OBJECT_ID_SWITCH: Oid = (1, 3, 6, 1, 4, 1, 99999, 1, 2)
_HR_STORAGE_RAM: Oid = (1, 3, 6, 1, 2, 1, 25, 2, 1, 2)
_MOD64 = 1 << 64
_MOD32 = 1 << 32


class SnapshotMib:
    def __init__(self) -> None:
        self._values: dict[Oid, Any] = {}
        self._keys: list[Oid] = []

    def update(self, values: dict[Oid, Any]) -> None:
        keys = sorted(values)
        self._values, self._keys = values, keys

    def read_variables(self, *var_binds: Any, **_context: Any) -> list[tuple[Any, Any]]:
        from pysnmp.proto import rfc1905  # noqa: PLC0415

        values = self._values
        return [
            (name, values.get(tuple(name), rfc1905.noSuchInstance)) for name, _value in var_binds
        ]

    def read_next_variables(self, *var_binds: Any, **_context: Any) -> list[tuple[Any, Any]]:
        from pysnmp.proto import rfc1902, rfc1905  # noqa: PLC0415

        keys, values = self._keys, self._values
        out = []
        for name, _value in var_binds:
            index = bisect.bisect_right(keys, tuple(name))
            if index < len(keys):
                out.append((rfc1902.ObjectName(keys[index]), values[keys[index]]))
            else:
                out.append((name, rfc1905.endOfMibView))
        return out


@dataclass(slots=True)
class InterfaceCounters:
    in_octets: float = 0.0
    out_octets: float = 0.0
    in_errors: float = 0.0
    out_errors: float = 0.0
    in_discards: float = 0.0
    out_discards: float = 0.0


@dataclass(slots=True)
class DeviceCounters:
    """Cumulative counters, integrated from the simulated rates."""

    interfaces: dict[str, InterfaceCounters] = field(default_factory=dict)

    def advance(self, state: DeviceState, dt: float) -> None:
        for name, iface in state.interfaces.items():
            c = self.interfaces.setdefault(name, InterfaceCounters())
            c.in_octets += iface.in_bps / 8.0 * dt
            c.out_octets += iface.out_bps / 8.0 * dt
            c.in_errors += iface.in_errors_ps * dt
            c.out_errors += iface.out_errors_ps * dt
            c.in_discards += iface.in_discards_ps * dt
            c.out_discards += iface.out_discards_ps * dt


def build_mib(
    spec: DeviceSpec, state: DeviceState, counters: DeviceCounters, uptime_ticks: int
) -> dict[Oid, Any]:
    """OID -> pysnmp value for the system group, IF-MIB and HOST-RESOURCES-MIB."""
    from pysnmp.proto import rfc1902  # noqa: PLC0415

    octets = rfc1902.OctetString
    values: dict[Oid, Any] = {
        (1, 3, 6, 1, 2, 1, 1, 1, 0): octets(
            f"NetSight simulated {spec.kind} {spec.name} (virtual device)"
        ),
        (1, 3, 6, 1, 2, 1, 1, 2, 0): rfc1902.ObjectIdentifier(
            SYS_OBJECT_ID_ROUTER if spec.kind == "router" else SYS_OBJECT_ID_SWITCH
        ),
        (1, 3, 6, 1, 2, 1, 1, 3, 0): rfc1902.TimeTicks(uptime_ticks % _MOD32),
        (1, 3, 6, 1, 2, 1, 1, 5, 0): octets(spec.name),
        (1, 3, 6, 1, 2, 1, 2, 1, 0): rfc1902.Integer32(len(spec.interfaces)),
    }
    for iface_spec in spec.interfaces:
        i = iface_spec.index
        iface = state.interfaces[iface_spec.name]
        c = counters.interfaces.get(iface_spec.name, InterfaceCounters())
        status = 1 if iface.oper_up else 2
        if_table = (1, 3, 6, 1, 2, 1, 2, 2, 1)
        if_x = (1, 3, 6, 1, 2, 1, 31, 1, 1, 1)
        values.update(
            {
                (*if_table, 1, i): rfc1902.Integer32(i),
                (*if_table, 2, i): octets(iface_spec.description),
                (*if_table, 3, i): rfc1902.Integer32(6),  # ethernetCsmacd
                (*if_table, 5, i): rfc1902.Gauge32(min(iface_spec.speed_bps, _MOD32 - 1)),
                (*if_table, 7, i): rfc1902.Integer32(1),
                (*if_table, 8, i): rfc1902.Integer32(status),
                (*if_table, 13, i): rfc1902.Counter32(int(c.in_discards) % _MOD32),
                (*if_table, 14, i): rfc1902.Counter32(int(c.in_errors) % _MOD32),
                (*if_table, 19, i): rfc1902.Counter32(int(c.out_discards) % _MOD32),
                (*if_table, 20, i): rfc1902.Counter32(int(c.out_errors) % _MOD32),
                (*if_x, 1, i): octets(iface_spec.name),
                (*if_x, 6, i): rfc1902.Counter64(int(c.in_octets) % _MOD64),
                (*if_x, 10, i): rfc1902.Counter64(int(c.out_octets) % _MOD64),
                (*if_x, 15, i): rfc1902.Gauge32(iface_spec.speed_bps // 1_000_000),
            }
        )
    # Two CPUs around the simulated average, one RAM storage entry.
    cpu = state.cpu_pct
    for cpu_index, load in ((1, cpu - 1.0), (2, cpu + 1.0)):
        values[(1, 3, 6, 1, 2, 1, 25, 3, 3, 1, 2, cpu_index)] = rfc1902.Integer32(
            round(min(100.0, max(0.0, load)))
        )
    hr_storage = (1, 3, 6, 1, 2, 1, 25, 2, 3, 1)
    used = round(spec.mem_total_kb * state.mem_used_pct / 100.0)
    values.update(
        {
            (*hr_storage, 1, 1): rfc1902.Integer32(1),
            (*hr_storage, 2, 1): rfc1902.ObjectIdentifier(_HR_STORAGE_RAM),
            (*hr_storage, 3, 1): octets("Physical memory"),
            (*hr_storage, 4, 1): rfc1902.Integer32(1024),
            (*hr_storage, 5, 1): rfc1902.Integer32(spec.mem_total_kb),
            (*hr_storage, 6, 1): rfc1902.Integer32(used),
        }
    )
    return values


@dataclass(frozen=True, slots=True)
class SnmpCredentials:
    community: str
    v3_user: str
    v3_auth_key: str
    v3_priv_key: str


class VirtualSnmpAgent:
    """One SNMP engine bound to one UDP port, answering for one virtual device."""

    def __init__(self, name: str, *, host: str, port: int, credentials: SnmpCredentials) -> None:
        self.name = name
        self.host = host
        self.port = port
        self.mib = SnapshotMib()
        self._credentials = credentials
        self._engine: Any = None
        self._transport: Any = None

    async def start(self) -> None:
        from pysnmp.carrier.asyncio.dgram import udp  # noqa: PLC0415
        from pysnmp.entity import config, engine  # noqa: PLC0415
        from pysnmp.entity.rfc3413 import cmdrsp, context  # noqa: PLC0415
        from pysnmp.proto import rfc1902  # noqa: PLC0415

        engine_id = b"\x80\x00\x1f\x88\x04" + self.name.encode()[:27]
        snmp_engine = engine.SnmpEngine(snmpEngineID=rfc1902.OctetString(engine_id))
        self._transport = udp.UdpTransport().open_server_mode((self.host, self.port))
        config.add_transport(snmp_engine, udp.DOMAIN_NAME, self._transport)
        await self._transport._lport  # wait until the socket is bound

        creds = self._credentials
        if creds.community:
            config.add_v1_system(snmp_engine, "netsight-area", creds.community)
            config.add_vacm_user(snmp_engine, 2, "netsight-area", "noAuthNoPriv", (1, 3, 6))
        if creds.v3_auth_key and creds.v3_priv_key:
            config.add_v3_user(
                snmp_engine,
                creds.v3_user,
                config.USM_AUTH_HMAC96_SHA,
                creds.v3_auth_key,
                config.USM_PRIV_CFB128_AES,
                creds.v3_priv_key,
            )
            config.add_vacm_user(snmp_engine, 3, creds.v3_user, "authPriv", (1, 3, 6))

        snmp_context = context.SnmpContext(snmp_engine)
        snmp_context.unregister_context_name(b"")
        snmp_context.register_context_name(b"", self.mib)
        cmdrsp.GetCommandResponder(snmp_engine, snmp_context)
        cmdrsp.NextCommandResponder(snmp_engine, snmp_context)
        cmdrsp.BulkCommandResponder(snmp_engine, snmp_context)
        self._engine = snmp_engine

    def stop(self) -> None:
        if self._engine is not None:
            self._engine.close_dispatcher()
            self._engine = None


def oids_with_prefix(values: Iterable[Oid], prefix: Oid) -> list[Oid]:
    return [oid for oid in values if oid[: len(prefix)] == prefix]
