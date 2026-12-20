# syntax=docker/dockerfile:1.7
# Build context: repository root. Targets:
#   agent      edge agent (SNMP, probes, syslog), small enough for a Raspberry Pi
#   simulator  virtual network devices with the control API
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie

FROM ghcr.io/astral-sh/uv:0.14.0 AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
# Workspace manifests first, so dependency layers are cached across code changes.
COPY pyproject.toml uv.lock ./
COPY libs/common/pyproject.toml libs/common/
COPY collectors/pyproject.toml collectors/
COPY backend/pyproject.toml backend/

FROM build AS build-agent
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package netsight-collectors
COPY libs/common libs/common
COPY collectors collectors
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package netsight-collectors

FROM build AS build-simulator
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package netsight-collectors --extra sim
COPY libs/common libs/common
COPY collectors collectors
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package netsight-collectors --extra sim

FROM ${PYTHON_IMAGE} AS runtime
RUN useradd --system --uid 10001 --no-create-home netsight
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

FROM runtime AS agent
COPY --from=build-agent /opt/venv /opt/venv
USER netsight
EXPOSE 5514/udp 9101
ENTRYPOINT ["netsight-agent"]

FROM runtime AS simulator
COPY --from=build-simulator /opt/venv /opt/venv
RUN mkdir /data && chown netsight /data
USER netsight
EXPOSE 8090 9102
ENTRYPOINT ["netsight-simulator"]
CMD ["serve"]
