"""Starting a library scan (used by the `startScan` operation and the `scan` command)."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.core.jobs import enqueue
from backend.core.serialize import SCAN_COLUMNS


class ScanConflict(Exception):
    """A whole-library scan job is already queued or running."""


class NoSuchFolder(Exception):
    pass


async def start_scan(
    conn: AsyncConnection, folder_id: int | None, allow_mass_missing: bool, user_id: int | None
) -> dict:
    """Return the scan row to follow. Only a live `scan_library` job with key `library` conflicts
    (the watcher's folder scans use other keys). A `running` row with no such job is stuck:
    a job is queued to resume it and that row is returned."""
    if folder_id is not None and (
        await conn.execute(text("SELECT 1 FROM folders WHERE id = :i"), {"i": folder_id})
    ).first() is None:
        raise NoSuchFolder
    live = (
        await conn.execute(
            text(
                "SELECT 1 FROM jobs WHERE job_type = 'scan_library' AND dedupe_key = 'library'"
                " AND status IN ('queued', 'running')"
            )
        )
    ).first()
    if live:
        raise ScanConflict
    stuck = (
        await conn.execute(
            text(f"SELECT {SCAN_COLUMNS} FROM scan_runs WHERE status = 'running' ORDER BY id LIMIT 1")
        )
    ).mappings().first()
    if stuck is not None:
        await enqueue(
            conn, "scan_library", "library", payload={"scan_run_id": stuck["id"]}, created_by=user_id
        )
        return dict(stuck)
    row = (
        await conn.execute(
            text(
                "INSERT INTO scan_runs (folder_id, started_by, allow_mass_missing)"
                f" VALUES (:f, :u, :m) RETURNING {SCAN_COLUMNS}"
            ),
            {"f": folder_id, "u": user_id, "m": allow_mass_missing},
        )
    ).mappings().one()
    await enqueue(
        conn, "scan_library", "library", payload={"scan_run_id": row["id"]}, created_by=user_id
    )
    return dict(row)
