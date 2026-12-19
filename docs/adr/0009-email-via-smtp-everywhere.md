# ADR-0009: Email through SMTP in every environment

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

Alerts are sent by email through a local SMTP server during development and through
Amazon SES in AWS. Two code paths (SMTP locally, SES API in the cloud) would mean the
cloud path is only exercised in the cloud.

## Decision

- The alerter has a single SMTP notifier (async).
- Locally it points at **Mailpit**, whose web UI shows the received emails in the demo.
- In AWS it points at the **SES SMTP interface** with SMTP credentials stored in Secrets
  Manager.

## Consequences

- The same code is tested locally and runs in the cloud; only configuration changes.
- SES sandbox restrictions (verified recipients) apply in AWS and are documented.
