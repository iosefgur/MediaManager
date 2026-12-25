"""Migration runner. Rules: docs/architecture.md, section Migrations."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import asyncpg

from backend.core.db import asyncpg_dsn

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "db" / "migrations"
LOCK_KEY = 7_243_001  # fixed, so two starts cannot migrate at once
_NAME = re.compile(r"^\d{4}_[a-z0-9_]+\.sql$")


class MigrationError(RuntimeError):
    pass


def _checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _files(directory: Path) -> dict[str, Path]:
    found = {p.stem: p for p in directory.glob("*.sql") if _NAME.match(p.name)}
    return dict(sorted(found.items()))


async def migrate(database_url: str, migrations_dir: Path | None = None) -> list[str]:
    """Apply new files in `db/migrations`; return the versions applied, in order."""
    files = _files(migrations_dir or MIGRATIONS_DIR)
    conn = await asyncpg.connect(asyncpg_dsn(database_url), timeout=15)
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", LOCK_KEY)
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version text PRIMARY KEY, sha256 text NOT NULL,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        applied = {
            r["version"]: r["sha256"]
            for r in await conn.fetch("SELECT version, sha256 FROM schema_migrations")
        }
        for version, digest in applied.items():
            if version not in files:
                raise MigrationError(f"applied migration {version} is missing from the folder")
            if _checksum(files[version]) != digest:
                raise MigrationError(f"migration {version} was changed after it was applied")
        new = [v for v in files if v not in applied]
        if applied and new and new[0] < max(applied):
            raise MigrationError(f"new migration {new[0]} sorts before an applied one")

        for version in new:
            script = files[version].read_text(encoding="utf-8")
            async with conn.transaction():
                await conn.execute(script)  # the raw driver sends the whole file as one script
                await conn.execute(
                    "INSERT INTO schema_migrations (version, sha256) VALUES ($1, $2)",
                    version,
                    _checksum(files[version]),
                )
        if new:
            # New tables and columns have no planner statistics until something analyzes them.
            await conn.execute("ANALYZE")
        return new
    finally:
        try:
            await conn.execute("SELECT pg_advisory_unlock($1)", LOCK_KEY)
        finally:
            await conn.close()
