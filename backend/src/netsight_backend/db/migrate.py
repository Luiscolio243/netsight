"""``netsight-migrate``: wait for the database, then upgrade the schema to the latest revision."""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import asyncpg
import structlog
from alembic import command
from alembic.config import Config

from netsight_backend.settings import DatabaseSettings
from netsight_common.logs import configure_logging

log = structlog.stdlib.get_logger(__name__)

MIGRATIONS = Path(__file__).parent / "migrations"


def alembic_config(url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["url"] = url
    return config


async def wait_for_database(dsn: str, timeout_s: float, *, interval_s: float = 1.0) -> None:
    deadline = time.monotonic() + timeout_s
    attempt = 0
    while True:
        attempt += 1
        try:
            connection = await asyncpg.connect(dsn, timeout=5)
        except (OSError, asyncpg.PostgresError, TimeoutError) as exc:
            if time.monotonic() >= deadline:
                raise
            log.info("waiting_for_database", attempt=attempt, error=type(exc).__name__)
            await asyncio.sleep(interval_s)
            continue
        await connection.close()
        return


def upgrade(settings: DatabaseSettings, revision: str = "head") -> None:
    asyncio.run(wait_for_database(settings.asyncpg_dsn(), settings.db_connect_timeout_s))
    command.upgrade(alembic_config(settings.sqlalchemy_url()), revision)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="netsight-migrate", description=__doc__)
    parser.add_argument("revision", nargs="?", default="head")
    args = parser.parse_args(argv)
    settings = DatabaseSettings()
    configure_logging("migrate")
    try:
        upgrade(settings, args.revision)
    except Exception:
        log.exception("migration_failed")
        sys.exit(1)
    log.info("migration_done", revision=args.revision)


if __name__ == "__main__":
    main()
