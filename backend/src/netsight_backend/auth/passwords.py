"""Password hashing with Argon2id (RFC 9106 low-memory profile, argon2-cffi defaults).

Hashing is CPU and memory heavy on purpose; the async helpers run it in a worker thread
so the event loop keeps serving other requests.
"""

from __future__ import annotations

import asyncio
from functools import cache

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """Whether the hash was made with weaker parameters than the current ones."""
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


@cache
def dummy_hash() -> str:
    """A valid hash to verify against when the user does not exist, so the response
    time does not reveal which usernames exist."""
    return hash_password("netsight-timing-equaliser")


async def hash_password_async(password: str) -> str:
    return await asyncio.to_thread(hash_password, password)


async def verify_password_async(password_hash: str | None, password: str) -> bool:
    """Verify ``password``; with ``password_hash=None`` burn the same time and fail."""
    if password_hash is None:
        await asyncio.to_thread(verify_password, dummy_hash(), password)
        return False
    return await asyncio.to_thread(verify_password, password_hash, password)
