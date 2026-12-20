"""API tables: users, anomalies, alerts; read-only role for dashboards.

- ``users``: dashboard/API accounts. ``token_version`` is part of every refresh token;
  bumping it (password change, deactivation, "log out everywhere") invalidates them.
- ``anomalies``: anomaly events, written by the detector (Phase 3). ``source`` names who
  produced the row (a model name, or ``ground_truth`` for simulator faults loaded for
  demos); ``(source, external_id)`` makes producers idempotent.
- ``alerts``: notifications raised from anomalies (Phase 4 adds rules and deliveries).
- ``netsight_reader``: NOLOGIN group role with SELECT on the data tables but not on
  ``users``. Login roles for Grafana and other read-only tools are made members of it by
  ``netsight-migrate`` (see :mod:`netsight_backend.db.bootstrap`). Roles are cluster-wide,
  so creation is conditional and the downgrade only revokes privileges.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-20
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

READER_ROLE = "netsight_reader"

TABLES = """
CREATE TABLE users (
    id             integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username       text        NOT NULL UNIQUE CHECK (username = lower(username) AND length(username) BETWEEN 1 AND 64),
    password_hash  text        NOT NULL,
    role           text        NOT NULL CHECK (role IN ('admin', 'viewer')),
    is_active      boolean     NOT NULL DEFAULT true,
    token_version  integer     NOT NULL DEFAULT 0,
    created_at     timestamptz NOT NULL DEFAULT now(),
    last_login_at  timestamptz
);

CREATE TABLE anomalies (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    device_id     integer     NOT NULL REFERENCES devices (id) ON DELETE CASCADE,
    interface_id  integer     REFERENCES interfaces (id) ON DELETE CASCADE,
    metric        text,
    kind          text,
    source        text        NOT NULL,
    external_id   text,
    severity      text        NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
    score         double precision,
    started_at    timestamptz NOT NULL,
    ended_at      timestamptz,
    detected_at   timestamptz NOT NULL DEFAULT now(),
    summary       text        NOT NULL DEFAULT '',
    details       jsonb       NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT uq_anomaly_source_ref UNIQUE (source, external_id),
    CONSTRAINT ck_anomaly_interval CHECK (ended_at IS NULL OR ended_at >= started_at)
);
CREATE INDEX ix_anomalies_device_started ON anomalies (device_id, started_at DESC, id DESC);
CREATE INDEX ix_anomalies_started ON anomalies (started_at DESC, id DESC);
CREATE INDEX ix_anomalies_open ON anomalies (device_id) WHERE ended_at IS NULL;

CREATE TABLE alerts (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    anomaly_id       bigint      REFERENCES anomalies (id) ON DELETE SET NULL,
    device_id        integer     REFERENCES devices (id) ON DELETE CASCADE,
    rule             text        NOT NULL,
    dedup_key        text        NOT NULL,
    severity         text        NOT NULL CHECK (severity IN ('info', 'warning', 'critical')),
    status           text        NOT NULL CHECK (status IN ('firing', 'resolved')),
    title            text        NOT NULL,
    message          text        NOT NULL DEFAULT '',
    fired_at         timestamptz NOT NULL DEFAULT now(),
    resolved_at      timestamptz,
    CONSTRAINT ck_alert_interval CHECK (resolved_at IS NULL OR resolved_at >= fired_at)
);
CREATE INDEX ix_alerts_fired ON alerts (fired_at DESC, id DESC);
CREATE INDEX ix_alerts_device_fired ON alerts (device_id, fired_at DESC, id DESC);
CREATE INDEX ix_alerts_firing_key ON alerts (dedup_key) WHERE status = 'firing';
"""

READABLE = (
    "devices, interfaces, series, samples, samples_5m, samples_1h, syslog_events, anomalies, alerts"
)

CREATE_READER = f"""
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{READER_ROLE}') THEN
        CREATE ROLE {READER_ROLE} NOLOGIN;
    END IF;
END
$$
"""


def _execute_script(script: str) -> None:
    """Run ``;``-separated statements one by one (asyncpg prepares a single command)."""
    for statement in script.split(";\n"):
        if statement.strip():
            op.execute(statement)


def upgrade() -> None:
    _execute_script(TABLES)
    op.execute(CREATE_READER)
    op.execute(f"GRANT USAGE ON SCHEMA public TO {READER_ROLE}")
    op.execute(f"GRANT SELECT ON {READABLE} TO {READER_ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL ON {READABLE} FROM {READER_ROLE}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {READER_ROLE}")
    op.execute("DROP TABLE IF EXISTS alerts, anomalies, users")
