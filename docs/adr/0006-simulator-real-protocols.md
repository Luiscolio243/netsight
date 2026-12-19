# ADR-0006: The device simulator speaks real protocols, plus a direct mode

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

The project must run end to end without hardware, and detection quality must be measured
against known faults. A simulator that writes directly to the bus is simple but leaves
the SNMP, syslog and probing code untested outside unit tests.

## Decision

- `netsight-simulator` serves N virtual devices over **real protocols**:
  - an SNMP agent (v2c and v3) with IF-MIB, HOST-RESOURCES-MIB and SNMPv2-MIB values,
    where counters are the integral of the simulated rate;
  - syslog messages over UDP (e.g. link up/down during flapping);
  - a TCP echo endpoint per device with injected delay and drops.
- Faults: link down, saturation, packet loss, flapping and gradual degradation. They are
  scheduled from a seed and can also be triggered through a small HTTP control API.
- Every fault is written to a **ground-truth log** used to measure detection delay.
- A **direct mode** publishes straight to the bus for load tests (pipeline capacity).
- A backfill command can generate past history so the dashboard and the detector have
  context right after `docker compose up`.
- Traffic and fault models live in `netsight_common.synth` and are shared with the
  offline labelled dataset generator in `ml/`.

## Consequences

- The real agent code paths run in every local session and in the integration test.
- ICMP cannot be simulated without `tc netem`; ICMP stays supported for real devices and
  the simulator exercises the TCP prober instead.
- A Python SNMP responder will not reach load-test volumes; that is what direct mode is
  for.
