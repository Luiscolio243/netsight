"""Alert state and notification deliveries (Phase 4, ADR-0014).

- ``alerts`` gains the series it is about (``interface_id``, ``metric``, ``kind``), how
  many anomalies it absorbed (``occurrences``) and the channels it was sent to. At most
  one alert per ``dedup_key`` (device, interface, metric) is firing, enforced by a unique
  partial index; a resolved one is reopened when its series misbehaves again within the
  rule's cooldown.
- ``alert_anomalies``: which anomalies an alert absorbed and which are still open. The
  anomaly is the primary key, so a redelivered event can never count twice; the alert
  resolves when its last open anomaly closes.
- ``notifications``: one row per notice (fired, escalated, reopened, resolved) and
  channel. It is an outbox: rows are written in the same transaction as the alert change
  and delivered after commit, so a crash in between leaves them pending, never lost.
  ``anomaly_id`` is what the notice is about (the text is rendered from the database at
  delivery, so a retry reads the same facts). A resolved notice waits until
  ``next_attempt_at`` and is cancelled if the alert reopens first.
  ``sample_ingested_at`` and ``notified_at`` give the alert latency.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-24
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = """
ALTER TABLE alerts
    ADD COLUMN interface_id integer REFERENCES interfaces (id) ON DELETE CASCADE,
    ADD COLUMN metric text,
    ADD COLUMN kind text,
    ADD COLUMN occurrences integer NOT NULL DEFAULT 1 CHECK (occurrences >= 1),
    ADD COLUMN channels text[] NOT NULL DEFAULT '{}',
    ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now();
DROP INDEX ix_alerts_firing_key;
CREATE UNIQUE INDEX uq_alerts_firing_key ON alerts (dedup_key) WHERE status = 'firing';
CREATE INDEX ix_alerts_key_resolved ON alerts (dedup_key, resolved_at DESC);
CREATE TABLE alert_anomalies (
    anomaly_id bigint      PRIMARY KEY REFERENCES anomalies (id) ON DELETE CASCADE,
    alert_id   bigint      NOT NULL REFERENCES alerts (id) ON DELETE CASCADE,
    open       boolean     NOT NULL DEFAULT true,
    added_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_alert_anomalies_alert ON alert_anomalies (alert_id) WHERE open;
CREATE TABLE notifications (
    id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    alert_id           bigint      NOT NULL REFERENCES alerts (id) ON DELETE CASCADE,
    anomaly_id         bigint      REFERENCES anomalies (id) ON DELETE SET NULL,
    kind               text        NOT NULL
                                   CHECK (kind IN ('fired', 'escalated', 'reopened', 'resolved')),
    channel            text        NOT NULL CHECK (channel IN ('telegram', 'email')),
    status             text        NOT NULL DEFAULT 'pending'
                                   CHECK (status IN ('pending', 'sent', 'failed', 'cancelled')),
    attempts           integer     NOT NULL DEFAULT 0,
    next_attempt_at    timestamptz NOT NULL DEFAULT now(),
    created_at         timestamptz NOT NULL DEFAULT now(),
    sample_ingested_at timestamptz,
    notified_at        timestamptz,
    error              text
);
CREATE INDEX ix_notifications_alert ON notifications (alert_id, id);
CREATE INDEX ix_notifications_due ON notifications (next_attempt_at) WHERE status = 'pending';
GRANT SELECT ON alert_anomalies, notifications TO netsight_reader
"""

DOWNGRADE = """
DROP TABLE IF EXISTS notifications, alert_anomalies;
DROP INDEX IF EXISTS ix_alerts_key_resolved;
DROP INDEX IF EXISTS uq_alerts_firing_key;
CREATE INDEX ix_alerts_firing_key ON alerts (dedup_key) WHERE status = 'firing';
ALTER TABLE alerts
    DROP COLUMN interface_id,
    DROP COLUMN metric,
    DROP COLUMN kind,
    DROP COLUMN occurrences,
    DROP COLUMN channels,
    DROP COLUMN updated_at
"""


def _execute_script(script: str) -> None:
    """Run ``;``-separated statements one by one (asyncpg prepares a single command)."""
    for statement in script.split(";\n"):
        if statement.strip():
            op.execute(statement)


def upgrade() -> None:
    _execute_script(UPGRADE)


def downgrade() -> None:
    _execute_script(DOWNGRADE)
