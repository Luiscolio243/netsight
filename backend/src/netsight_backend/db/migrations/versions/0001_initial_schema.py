"""Initial schema: inventory, series, samples and syslog hypertables, rollups.

Storage layout (ADR-0004): one narrow ``samples`` hypertable keyed by ``series_id``.

==================  ==========  ===========  =========
relation            bucket      compressed   retention
==================  ==========  ===========  =========
samples             raw         after 3 d    30 days
samples_5m          5 minutes   -            180 days
samples_1h          1 hour      -            2 years
syslog_events       raw         after 7 d    30 days
==================  ==========  ===========  =========

Both rollups are real-time continuous aggregates (``materialized_only = false``): queries
see the materialised buckets plus the not-yet-materialised tail. The refresh window
starts 8 days back so a simulator backfill of up to a week gets materialised too.

Revision ID: 0001
Revises:
Create Date: 2026-12-19
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RAW_RETENTION = "30 days"
RAW_COMPRESS_AFTER = "3 days"
ROLLUP_REFRESH_START = "8 days"

TABLES = """
CREATE TABLE devices (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        text        NOT NULL UNIQUE,
    address     text,
    sys_name    text,
    sys_descr   text,
    agent       text,
    first_seen  timestamptz NOT NULL DEFAULT now(),
    last_seen   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE interfaces (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    device_id   integer NOT NULL REFERENCES devices (id) ON DELETE CASCADE,
    name        text    NOT NULL,
    if_index    integer,
    description text,
    speed_bps   bigint,
    CONSTRAINT uq_interface_name UNIQUE (device_id, name)
);

CREATE TABLE series (
    id           integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    device_id    integer NOT NULL REFERENCES devices (id) ON DELETE CASCADE,
    interface_id integer REFERENCES interfaces (id) ON DELETE CASCADE,
    metric       text    NOT NULL,
    CONSTRAINT uq_series_key UNIQUE NULLS NOT DISTINCT (device_id, interface_id, metric)
);

-- No foreign key from samples to series: it would cost a lookup per inserted row.
CREATE TABLE samples (
    series_id integer          NOT NULL,
    ts        timestamptz      NOT NULL,
    value     double precision NOT NULL,
    PRIMARY KEY (series_id, ts)
);
SELECT create_hypertable('samples', by_range('ts', INTERVAL '1 day'));
ALTER TABLE samples SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'series_id',
    timescaledb.compress_orderby = 'ts DESC'
);

CREATE TABLE syslog_events (
    event_id    uuid        NOT NULL,
    ts          timestamptz NOT NULL,
    received_at timestamptz NOT NULL,
    device_id   integer REFERENCES devices (id) ON DELETE SET NULL,
    agent       text        NOT NULL,
    source_ip   inet        NOT NULL,
    facility    smallint,
    severity    smallint,
    hostname    text,
    app         text,
    message     text        NOT NULL,
    PRIMARY KEY (event_id, ts)
);
SELECT create_hypertable('syslog_events', by_range('ts', INTERVAL '7 days'));
CREATE INDEX ix_syslog_device_ts ON syslog_events (device_id, ts DESC);
ALTER TABLE syslog_events SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'device_id',
    timescaledb.compress_orderby = 'ts DESC'
);
"""

ROLLUP_5M = """
CREATE MATERIALIZED VIEW samples_5m
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT series_id,
       time_bucket(INTERVAL '5 minutes', ts) AS bucket,
       avg(value) AS avg,
       min(value) AS min,
       max(value) AS max,
       sum(value) AS sum,
       count(*)   AS n
FROM samples
GROUP BY series_id, bucket
WITH NO DATA
"""

ROLLUP_1H = """
CREATE MATERIALIZED VIEW samples_1h
WITH (timescaledb.continuous, timescaledb.materialized_only = false) AS
SELECT series_id,
       time_bucket(INTERVAL '1 hour', bucket) AS bucket,
       sum(sum) / sum(n) AS avg,
       min(min) AS min,
       max(max) AS max,
       sum(sum) AS sum,
       sum(n)   AS n
FROM samples_5m
GROUP BY series_id, time_bucket(INTERVAL '1 hour', bucket)
WITH NO DATA
"""

POLICIES = f"""
SELECT add_compression_policy('samples', INTERVAL '{RAW_COMPRESS_AFTER}');
SELECT add_retention_policy('samples', INTERVAL '{RAW_RETENTION}');
SELECT add_compression_policy('syslog_events', INTERVAL '7 days');
SELECT add_retention_policy('syslog_events', INTERVAL '30 days');

SELECT add_continuous_aggregate_policy('samples_5m',
    start_offset => INTERVAL '{ROLLUP_REFRESH_START}',
    end_offset => INTERVAL '5 minutes',
    schedule_interval => INTERVAL '1 minute');
SELECT add_retention_policy('samples_5m', INTERVAL '180 days');

SELECT add_continuous_aggregate_policy('samples_1h',
    start_offset => INTERVAL '{ROLLUP_REFRESH_START}',
    end_offset => INTERVAL '1 hour',
    schedule_interval => INTERVAL '10 minutes');
SELECT add_retention_policy('samples_1h', INTERVAL '2 years');
"""


def _execute_script(script: str) -> None:
    """Run ``;``-separated statements one by one (asyncpg prepares a single command)."""
    for statement in script.split(";\n"):
        lines = [line for line in statement.splitlines() if not line.lstrip().startswith("--")]
        if "\n".join(lines).strip():
            op.execute(statement)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    _execute_script(TABLES)
    # Continuous aggregates cannot be created inside a transaction block.
    with op.get_context().autocommit_block():
        op.execute(ROLLUP_5M)
        op.execute(ROLLUP_1H)
    _execute_script(POLICIES)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP MATERIALIZED VIEW IF EXISTS samples_1h")
        op.execute("DROP MATERIALIZED VIEW IF EXISTS samples_5m")
    op.execute("DROP TABLE IF EXISTS syslog_events, samples, series, interfaces, devices")
