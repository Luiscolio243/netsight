# ADR-0007: uv workspace monorepo with a shared `libs/common` package

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

Four Python components (agent/simulator, backend, ml, shared code) live in one
repository. They must share message schemas, the `MessageBus` and the synthetic data
models, while the edge agent must stay small. The project targets Python 3.12, which was
not installed on the development machine.

## Decision

- **uv** manages dependencies and the Python toolchain (installs 3.12 without touching
  other system Pythons).
- One **uv workspace** at the repository root with members `libs/common`, `collectors`,
  `backend` and `ml`, one lockfile (`uv.lock`), `src/` layout and `tests/` per member.
- `libs/common` (`netsight_common`) holds schemas, `MessageBus` and its implementations,
  logging and metrics helpers, and the synthetic traffic/fault models (numpy as an
  optional extra, so the agent does not pull it).
- Shared tool configuration at the root: ruff (lint + format), mypy `--strict`, pytest,
  coverage (≥ 70 % for `backend/` and `ml/`), pre-commit.
- Dockerfiles install only the member they need from the shared lockfile.

## Consequences

- Reproducible installs everywhere (local, CI, images) from one lockfile.
- Adds `libs/` to the layout described in `CLAUDE.md`.
- Contributors need uv; the `Makefile` wraps the common commands.
