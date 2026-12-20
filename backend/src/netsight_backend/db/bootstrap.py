"""Idempotent post-migration setup: the first admin account and the read-only login role.

Both steps only run when their password is configured, and neither overwrites an
existing admin account, so restarts and re-deploys are safe.
"""

from __future__ import annotations

import asyncpg
import structlog

from netsight_backend.auth.passwords import MIN_PASSWORD_LENGTH, hash_password_async
from netsight_backend.settings import BootstrapSettings

log = structlog.stdlib.get_logger(__name__)

READER_ROLE = "netsight_reader"


async def ensure_admin(connection: asyncpg.Connection, username: str, password: str) -> bool:
    """Create an admin named ``username`` unless a user with that name exists.

    Returns whether a user was created.
    """
    username = username.strip().lower()
    if len(password) < MIN_PASSWORD_LENGTH:
        msg = f"the bootstrap admin password needs at least {MIN_PASSWORD_LENGTH} characters"
        raise ValueError(msg)
    if await connection.fetchval("SELECT 1 FROM users WHERE username = $1", username):
        return False
    password_hash = await hash_password_async(password)
    status = await connection.execute(
        "INSERT INTO users (username, password_hash, role) VALUES ($1, $2, 'admin') "
        "ON CONFLICT (username) DO NOTHING",
        username,
        password_hash,
    )
    return status.endswith(" 1")


async def ensure_reader_login(connection: asyncpg.Connection, role: str, password: str) -> None:
    """Create (or update the password of) a login role that is a member of the reader role.

    Role names and passwords cannot be bind parameters in DDL, so the statement is built
    server-side with ``format('%I', '%L')``, which quotes both safely.
    """
    exists = await connection.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", role)
    verb = "ALTER" if exists else "CREATE"
    statement = await connection.fetchval(
        f"SELECT format('{verb} ROLE %I LOGIN PASSWORD %L', $1::text, $2::text)", role, password
    )
    await connection.execute(statement)
    grant = await connection.fetchval(f"SELECT format('GRANT {READER_ROLE} TO %I', $1::text)", role)
    await connection.execute(grant)
    database = await connection.fetchval("SELECT current_database()")
    connect = await connection.fetchval(
        "SELECT format('GRANT CONNECT ON DATABASE %I TO %I', $1::text, $2::text)", database, role
    )
    await connection.execute(connect)


async def bootstrap(settings: BootstrapSettings) -> None:
    connection = await asyncpg.connect(settings.asyncpg_dsn())
    try:
        if settings.bootstrap_admin_password is not None:
            created = await ensure_admin(
                connection,
                settings.bootstrap_admin_user,
                settings.bootstrap_admin_password.get_secret_value(),
            )
            log.info(
                "bootstrap_admin",
                username=settings.bootstrap_admin_user,
                created=created,
            )
        if settings.readonly_db_user and settings.readonly_db_password is not None:
            await ensure_reader_login(
                connection,
                settings.readonly_db_user,
                settings.readonly_db_password.get_secret_value(),
            )
            log.info("bootstrap_reader_role", role=settings.readonly_db_user)
    finally:
        await connection.close()
