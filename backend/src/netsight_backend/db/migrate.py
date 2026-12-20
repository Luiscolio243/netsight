"""``netsight-migrate``: wait for the database, upgrade the schema, then run the bootstrap.

The bootstrap (first admin account, read-only login role) is idempotent and only does
something when its passwords are configured; see :mod:`netsight_backend.db.bootstrap`.
"""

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

from netsight_backend.db.bootstrap import bootstrap
from netsight_backend.settings import BootstrapSettings, DatabaseSettings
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
    parser.add_argument("--no-bootstrap", action="store_true", help="only upgrade the schema")
    args = parser.parse_args(argv)
    settings = BootstrapSettings()
    configure_logging("migrate")
    try:
        upgrade(settings, args.revision)
        if not args.no_bootstrap and args.revision == "head":
            asyncio.run(bootstrap(settings))
    except Exception:
        log.exception("migration_failed")
        sys.exit(1)
    log.info("migration_done", revision=args.revision)


if __name__ == "__main__":
    main()
