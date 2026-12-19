# ADR-0005: One edge agent with pluggable collectors; rates computed at the edge

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

Collection must run in Docker and on a Raspberry Pi (arm64) with little memory. SNMP
interface counters are cumulative (Counter64) and must be turned into rates, handling
counter wraps and device reboots.

## Decision

- A single asyncio process, `netsight-agent`, runs the enabled collectors as tasks:
  SNMP poller (pysnmp, v2c and v3), ICMP/TCP prober, UDP syslog listener.
- Configuration is one YAML file validated with Pydantic (devices, SNMP version and
  credentials *references*, intervals). Secrets come from environment variables, never
  from the YAML.
- The agent keeps the previous counter per interface and publishes **rates**; it detects
  wraps and resets using `sysUpTime` and drops the affected interval instead of
  emitting a bogus spike.
- A bounded in-memory buffer absorbs short bus outages; dropped samples are counted and
  exported as a metric.
- The agent depends only on `netsight_common` (no FastAPI, SQLAlchemy or ML libraries).

## Consequences

- One small image to build for amd64 and arm64, one process to supervise on the Pi.
- The backend stays stateless with respect to counters.
- A crash of the agent loses the in-memory buffer; acceptable for monitoring data.
