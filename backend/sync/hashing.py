"""Streaming BLAKE3 of an original, refusing files that are still being written."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

import blake3

from .library import SettingsLike, open_readonly

CHUNK = 1024 * 1024


class FileUnstable(Exception):
    """Size or modification time moved while (or just before) the file was read. Try next scan."""


class FileEmpty(Exception):
    """Zero bytes: nothing to hash, and `assets.byte_size` must be positive."""


@dataclass(frozen=True)
class Hashed:
    digest: bytes
    size: int
    mtime_ns: int


def hash_file(settings: SettingsLike, relative_path: str, *, quiet_seconds: float = 2.0) -> Hashed:
    """BLAKE3 of the file, read once in 1 MiB chunks.

    Raises FileUnstable if the file was modified within `quiet_seconds` (it may still be copied),
    or if its size or mtime differ between the start and the end of the read. Raises FileEmpty for
    an empty file, FileNotFoundError / PermissionError / OSError as the system reports them.
    """
    with open_readonly(settings, relative_path) as f:
        before = os.fstat(f.fileno())
        if before.st_size == 0:
            raise FileEmpty
        age = time.time() - before.st_mtime_ns / 1e9
        if quiet_seconds > 0 and age < quiet_seconds:
            raise FileUnstable
        h = blake3.blake3()
        total = 0
        while True:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            total += len(chunk)
            h.update(chunk)
        after = os.fstat(f.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or total != before.st_size:
        raise FileUnstable
    return Hashed(h.digest(), before.st_size, before.st_mtime_ns)
