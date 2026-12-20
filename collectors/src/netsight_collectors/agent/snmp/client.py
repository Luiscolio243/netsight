"""SNMP client interface and its pysnmp (asyncio) implementation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from netsight_collectors.agent.snmp.oids import Oid

type SnmpValue = int | str | Oid | None


class SnmpError(Exception):
    """The device did not answer, or answered with an error."""


@dataclass(frozen=True, slots=True)
class SnmpTarget:
    host: str
    port: int
    version: Literal["2c", "3"]
    timeout_s: float = 2.0
    retries: int = 1
    max_repetitions: int = 25
    community: str | None = None
    user: str | None = None
    auth_protocol: str = "sha"
    auth_key: str | None = None
    priv_protocol: str = "aes"
    priv_key: str | None = None
    context_name: str = ""

    def __repr__(self) -> str:  # never print secrets
        return f"SnmpTarget({self.host}:{self.port}, v{self.version})"


class SnmpClient(Protocol):
    async def get(self, target: SnmpTarget, oids: Sequence[Oid]) -> dict[Oid, SnmpValue]: ...

    async def walk(
        self, target: SnmpTarget, columns: Sequence[Oid]
    ) -> dict[Oid, dict[Oid, SnmpValue]]:
        """Read table columns: ``{column: {row_index: value}}``."""
        ...

    def close(self) -> None: ...


class PysnmpClient:
    """GET and multi-column GETBULK walks with pysnmp's asyncio high-level API."""

    _MAX_WALK_REQUESTS = 1000

    def __init__(self) -> None:
        from pysnmp.hlapi.v3arch.asyncio import SnmpEngine  # noqa: PLC0415 - heavy import

        self._engine = SnmpEngine()
        self._transports: dict[tuple[str, int, float, int], Any] = {}

    def close(self) -> None:
        self._engine.close_dispatcher()

    async def get(self, target: SnmpTarget, oids: Sequence[Oid]) -> dict[Oid, SnmpValue]:
        from pysnmp.hlapi.v3arch.asyncio import ObjectIdentity, ObjectType, get_cmd  # noqa: PLC0415

        auth, transport, context = await self._session(target)
        error_indication, error_status, error_index, var_binds = await get_cmd(
            self._engine,
            auth,
            transport,
            context,
            *[ObjectType(ObjectIdentity(oid)) for oid in oids],
            lookupMib=False,
        )
        _raise_on_error(error_indication, error_status, error_index)
        return {tuple(vb[0]): convert_value(vb[1]) for vb in var_binds}

    async def walk(
        self, target: SnmpTarget, columns: Sequence[Oid]
    ) -> dict[Oid, dict[Oid, SnmpValue]]:
        from pysnmp.hlapi.v3arch.asyncio import ObjectIdentity, ObjectType, bulk_cmd  # noqa: PLC0415

        auth, transport, context = await self._session(target)
        result: dict[Oid, dict[Oid, SnmpValue]] = {column: {} for column in columns}
        cursor: dict[Oid, Oid] = {column: column for column in columns}
        for _ in range(self._MAX_WALK_REQUESTS):
            if not cursor:
                return result
            active = list(cursor)
            error_indication, error_status, error_index, var_binds = await bulk_cmd(
                self._engine,
                auth,
                transport,
                context,
                0,
                target.max_repetitions,
                *[ObjectType(ObjectIdentity(cursor[column])) for column in active],
                lookupMib=False,
            )
            _raise_on_error(error_indication, error_status, error_index)
            finished: set[Oid] = set()
            width = len(active)
            for row_start in range(0, len(var_binds), width):
                row = var_binds[row_start : row_start + width]
                for column, var_bind in zip(active, row, strict=False):
                    if column in finished:
                        continue
                    oid: Oid = tuple(var_bind[0])
                    value = convert_value(var_bind[1])
                    if oid[: len(column)] != column or value is None or oid <= cursor[column]:
                        finished.add(column)
                        continue
                    result[column][oid[len(column) :]] = value
                    cursor[column] = oid
            if not var_binds:
                finished.update(active)
            for column in finished:
                cursor.pop(column, None)
        msg = f"walk of {target!r} did not finish after {self._MAX_WALK_REQUESTS} requests"
        raise SnmpError(msg)

    async def _session(self, target: SnmpTarget) -> tuple[Any, Any, Any]:
        from pysnmp.hlapi.v3arch.asyncio import ContextData, UdpTransportTarget  # noqa: PLC0415

        key = (target.host, target.port, target.timeout_s, target.retries)
        transport = self._transports.get(key)
        if transport is None:
            try:
                transport = await UdpTransportTarget.create(
                    (target.host, target.port), timeout=target.timeout_s, retries=target.retries
                )
            except Exception as exc:  # name resolution and socket errors
                msg = f"cannot reach {target!r}: {exc}"
                raise SnmpError(msg) from exc
            self._transports[key] = transport
        return _auth_data(target), transport, ContextData(contextName=target.context_name)


def _auth_data(target: SnmpTarget) -> Any:
    from pysnmp.hlapi.v3arch.asyncio import (  # noqa: PLC0415
        CommunityData,
        UsmUserData,
        usm3DESEDEPrivProtocol,
        usmAesCfb128Protocol,
        usmAesCfb192Protocol,
        usmAesCfb256Protocol,
        usmDESPrivProtocol,
        usmHMAC128SHA224AuthProtocol,
        usmHMAC192SHA256AuthProtocol,
        usmHMAC256SHA384AuthProtocol,
        usmHMAC384SHA512AuthProtocol,
        usmHMACMD5AuthProtocol,
        usmHMACSHAAuthProtocol,
        usmNoPrivProtocol,
    )

    if target.version == "2c":
        # SNMPv2c is offered for devices without v3 support; v3 is recommended.
        return CommunityData(target.community or "", mpModel=1)  # noqa: S508
    auth_protocols = {
        "md5": usmHMACMD5AuthProtocol,
        "sha": usmHMACSHAAuthProtocol,
        "sha224": usmHMAC128SHA224AuthProtocol,
        "sha256": usmHMAC192SHA256AuthProtocol,
        "sha384": usmHMAC256SHA384AuthProtocol,
        "sha512": usmHMAC384SHA512AuthProtocol,
    }
    priv_protocols = {
        "none": usmNoPrivProtocol,
        "des": usmDESPrivProtocol,
        "3des": usm3DESEDEPrivProtocol,
        "aes": usmAesCfb128Protocol,
        "aes192": usmAesCfb192Protocol,
        "aes256": usmAesCfb256Protocol,
    }
    return UsmUserData(
        target.user or "",
        authKey=target.auth_key,
        privKey=target.priv_key if target.priv_protocol != "none" else None,
        authProtocol=auth_protocols[target.auth_protocol],
        privProtocol=priv_protocols[target.priv_protocol],
    )


def convert_value(value: Any) -> SnmpValue:
    """pyasn1/pysnmp value to a plain Python value (``None`` for missing objects)."""
    from pyasn1.type import univ  # noqa: PLC0415
    from pysnmp.proto import rfc1905  # noqa: PLC0415

    if isinstance(value, rfc1905.NoSuchObject | rfc1905.NoSuchInstance | rfc1905.EndOfMibView):
        return None
    if isinstance(value, univ.Null):
        return None
    if isinstance(value, univ.ObjectIdentifier):
        return tuple(value)
    if isinstance(value, univ.OctetString):
        return bytes(value.asOctets()).decode("utf-8", errors="replace")
    if isinstance(value, univ.Integer):
        return int(value)
    return str(value)


def _raise_on_error(error_indication: Any, error_status: Any, error_index: Any) -> None:
    if error_indication:
        raise SnmpError(str(error_indication))
    if error_status and int(error_status) != 0:
        msg = f"{error_status.prettyPrint()} at varbind {int(error_index)}"
        raise SnmpError(msg)
