# syntax=docker/dockerfile:1.7
# Build context: repository root. One image for the backend services; the command picks
# the service (netsight-migrate, netsight-writer, netsight-api, netsight-detector,
# netsight-seed-demo).
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.14.0

FROM ${UV_IMAGE} AS uv
FROM --platform=$BUILDPLATFORM ${UV_IMAGE} AS uv-native

# ------------------------------------------------------------------------- model
# The detector's model bundle (ADR-0013) is trained here, on the build machine's own
# architecture: it is NumPy/scikit-learn data that loads the same on amd64 and arm64, and
# training under emulation would take many times longer. Seeds are fixed, so every build
# trains the same bundle; this stage only reruns when ml/ or the lockfile change.
FROM --platform=$BUILDPLATFORM ${PYTHON_IMAGE} AS model
COPY --from=uv-native /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/ml-venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY libs/common/pyproject.toml libs/common/
COPY collectors/pyproject.toml collectors/
COPY backend/pyproject.toml backend/
COPY ml/pyproject.toml ml/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package netsight-ml
COPY libs/common libs/common
COPY ml ml
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package netsight-ml
RUN /opt/ml-venv/bin/netsight-ml train --out /opt/netsight/model

# ------------------------------------------------------------------------- services
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY libs/common/pyproject.toml libs/common/
COPY collectors/pyproject.toml collectors/
COPY backend/pyproject.toml backend/
COPY ml/pyproject.toml ml/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-workspace --package netsight-backend
COPY libs/common libs/common
COPY ml ml
COPY backend backend
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --package netsight-backend
# The scientific packages ship their own test suites (~130 MB); nothing imports them.
RUN find /opt/venv/lib/python3.12/site-packages -mindepth 2 -type d -name tests -prune \
        -exec rm -rf {} +

FROM ${PYTHON_IMAGE} AS runtime
RUN useradd --system --uid 10001 --no-create-home netsight
COPY --from=build /opt/venv /opt/venv
COPY --from=model /opt/netsight/model /opt/netsight/model
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
USER netsight
EXPOSE 8000 9103 9104
CMD ["netsight-writer"]
