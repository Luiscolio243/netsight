"""Agent entry point: schedules polls, probes and the syslog listener for every device."""

from __future__ import annotations

import asyncio
import os
import socket
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import structlog

from netsight_collectors.agent.config import (
    AgentConfig,
    AgentSettings,
    ConfigError,
    DeviceConfig,
    load_config,
    resolve_snmp_secrets,
)
from netsight_collectors.agent.probes import Prober, make_prober
from netsight_collectors.agent.publisher import BufferedPublisher
from netsight_collectors.agent.snmp.client import PysnmpClient, SnmpClient, SnmpTarget
from netsight_collectors.agent.snmp.poller import PolledDevice, SnmpPoller
from netsight_collectors.agent.syslog import DeviceResolver, SyslogCollector
from netsight_common.bus import MessageBus, create_bus
from netsight_common.logs import configure_logging
from netsight_common.observability import start_metrics_server
from netsight_common.runtime import install_signal_handlers, run_every
from netsight_common.schemas import MetricBatch, Topic, encode
from netsight_common.synth.noise import stable_id, uniform
from netsight_common.timeutil import utcnow

log = structlog.stdlib.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class DeviceRuntime:
    config: DeviceConfig
    polled: PolledDevice
    prober: Prober | None


def build_target(device: DeviceConfig, env: Mapping[str, str]) -> SnmpTarget:
    snmp = device.snmp
    secrets = resolve_snmp_secrets(snmp, env)
    return SnmpTarget(
        host=device.address,
        port=snmp.port,
        version=snmp.version,
        timeout_s=snmp.timeout_s,
        retries=snmp.retries,
        max_repetitions=snmp.max_repetitions,
        community=secrets.community.get_secret_value() if secrets.community else None,
        user=snmp.user,
        auth_protocol=snmp.auth_protocol,
        auth_key=secrets.auth_key.get_secret_value() if secrets.auth_key else None,
        priv_protocol=snmp.priv_protocol,
        priv_key=secrets.priv_key.get_secret_value() if secrets.priv_key else None,
        context_name=snmp.context_name,
    )


class Agent:
    def __init__(
        self,
        config: AgentConfig,
        bus: MessageBus,
        *,
        env: Mapping[str, str],
        snmp_client: SnmpClient | None = None,
        prober_factory: Callable[[str], Prober | None] = make_prober,
    ) -> None:
        self._config = config
        self._bus = bus
        self._client = snmp_client
        self._devices = [
            DeviceRuntime(
                config=device,
                polled=PolledDevice(
                    name=device.name,
                    target=build_target(device, env),
                    address=device.address,
                    interfaces=frozenset(device.interfaces) if device.interfaces else None,
                ),
                prober=prober_factory(device.probe.method),
            )
            for device in config.devices
            if device.enabled
        ]
        self.publisher = BufferedPublisher(bus, max_buffer=config.buffer_size)

    async def run(self, stop: asyncio.Event) -> None:
        client = self._client or PysnmpClient()
        poller = SnmpPoller(client, agent_id=self._config.agent_id)
        polls = asyncio.Semaphore(self._config.max_concurrent_polls)
        transport: asyncio.BaseTransport | None = None
        log.info("agent_started", devices=len(self._devices), agent_id=self._config.agent_id)
        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(self.publisher.run(stop), name="publisher")
                for device in self._devices:
                    self._schedule(tasks, device, poller, polls, stop)
                if self._config.syslog.enabled:
                    transport, collector = await self._start_syslog()
                    tasks.create_task(
                        collector.run_flusher(self._config.syslog.flush_s, stop), name="syslog"
                    )
        finally:
            if transport is not None:
                transport.close()
            if self._client is None:
                client.close()
            log.info("agent_stopped", dropped=self.publisher.dropped)

    def _schedule(
        self,
        tasks: asyncio.TaskGroup,
        device: DeviceRuntime,
        poller: SnmpPoller,
        polls: asyncio.Semaphore,
        stop: asyncio.Event,
    ) -> None:
        intervals = device.config.intervals
        # Spread devices over the interval instead of polling them all at once.
        spread = uniform(stable_id(device.config.name))

        async def poll() -> None:
            async with polls:
                batch = await poller.poll(device.polled)
            self.publisher.submit(Topic.METRICS, encode(batch))

        async def inventory() -> None:
            async with polls:
                info = await poller.inventory(device.polled)
            if info is not None:
                self.publisher.submit(Topic.INVENTORY, encode(info))

        tasks.create_task(
            run_every(intervals.snmp_s, poll, stop, offset_s=spread * intervals.snmp_s, name="poll")
        )
        tasks.create_task(run_every(intervals.inventory_s, inventory, stop, name="inventory"))

        prober = device.prober
        if prober is not None:

            async def probe() -> None:
                ts = utcnow()
                result = await prober.probe(device.config.address, device.config.probe)
                batch = MetricBatch(
                    device=device.config.name,
                    ts=ts,
                    source="probe",
                    agent=self._config.agent_id,
                    samples=tuple(result.samples()),
                )
                self.publisher.submit(Topic.METRICS, encode(batch))

            tasks.create_task(
                run_every(
                    intervals.probe_s,
                    probe,
                    stop,
                    offset_s=spread * intervals.probe_s,
                    name="probe",
                )
            )

    async def _start_syslog(self) -> tuple[asyncio.BaseTransport, SyslogCollector]:
        loop = asyncio.get_running_loop()
        resolver = DeviceResolver(d.config.name for d in self._devices)
        for device in self._devices:
            try:
                infos = await loop.getaddrinfo(device.config.address, None, family=socket.AF_INET)
            except OSError:
                continue
            for info in infos:
                resolver.add_address(str(info[4][0]), device.config.name)
        collector = SyslogCollector(
            agent_id=self._config.agent_id,
            resolver=resolver,
            submit=self.publisher.submit,
            max_batch=self._config.syslog.max_batch,
        )
        syslog = self._config.syslog
        transport, _ = await loop.create_datagram_endpoint(
            lambda: collector, local_addr=(syslog.host, syslog.port)
        )
        log.info("syslog_listening", host=syslog.host, port=syslog.port)
        return transport, collector


async def _amain(settings: AgentSettings, config: AgentConfig) -> None:
    stop = asyncio.Event()
    install_signal_handlers(stop)
    bus = create_bus(settings.bus_url)
    try:
        agent = Agent(config, bus, env=os.environ)
        await agent.run(stop)
    finally:
        await bus.close()


def main() -> None:
    settings = AgentSettings()
    configure_logging("agent", settings.log_level, json=settings.log_json)
    try:
        config = load_config(settings.config_path)
        for device in config.devices:  # fail fast on missing secrets
            build_target(device, os.environ)
    except ConfigError as exc:
        log.error("invalid_config", error=str(exc), path=str(settings.config_path))
        sys.exit(2)
    start_metrics_server(settings.metrics_port, component="agent")
    asyncio.run(_amain(settings, config))


if __name__ == "__main__":
    main()
