"""Passwords (argon2id) and session tokens."""

from __future__ import annotations

import asyncio
import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# OWASP minimum for argon2id (19 MiB, 2 passes). Small on purpose: the NAS has 4 GB of RAM.
_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_slots = asyncio.Semaphore(2)  # at most two hashes in memory at once
_dummy: str | None = None


def hash_password_sync(password: str) -> str:
    return _hasher.hash(password)


async def hash_password(password: str) -> str:
    async with _slots:
        return await asyncio.to_thread(_hasher.hash, password)


def _verify(stored: str, password: str) -> bool:
    try:
        return _hasher.verify(stored, password)
    except (VerificationError, InvalidHashError):
        return False


async def verify_password(stored: str | None, password: str) -> bool:
    """With `stored` None (unknown user) it still spends the same time, then answers False."""
    global _dummy
    if stored is None:
        if _dummy is None:
            _dummy = hash_password_sync("not-a-real-password")
        stored, expected = _dummy, False
    else:
        expected = True
    async with _slots:
        ok = await asyncio.to_thread(_verify, stored, password)
    return ok and expected


def new_token() -> tuple[str, bytes]:
    """A random token for the client, and the SHA-256 that is stored."""
    token = secrets.token_urlsafe(32)
    return token, token_digest(token)


def token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()
