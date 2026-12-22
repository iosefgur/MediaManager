"""Starting a library scan (used by the `startScan` operation and the `scan` command)."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.core.jobs import enqueue
from backend.core.serialize import SCAN_COLUMNS


class ScanConflict(Exception):
    """A whole-library scan job is already queued or running. `scan_id` is the running scan, or
    None if the job is only queued (for example by the weekly schedule)."""

    def __init__(self, scan_id: int | None = None) -> None:
        super().__init__(scan_id)
        self.scan_id = scan_id


class NoSuchFolder(Exception):
    pass


async def running_scan_id(conn: AsyncConnection) -> int | None:
    """The scan in progress, or None (a scan may be queued but not started)."""
    return (
        await conn.execute(text("SELECT id FROM scan_runs WHERE status = 'running' ORDER BY id LIMIT 1"))
    ).scalar()


async def queue_scheduled_scan(conn: AsyncConnection, interval_days: int) -> bool:
    """Queue the weekly whole-library scan if it is due (docs/architecture.md, "Scans: schedule
    and report"). The week counts from the last completed whole-library scan. Never enqueues onto a
    live scan job (that would make it run again). A whole-library scan that started in the last 24
    hours, whatever its outcome, delays the next try, so a failing scan is tried once a day.
    Returns True if a job was queued."""
    await conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('scan_schedule'))"))
    blocked = (
        await conn.execute(
            text(
                "SELECT"
                " EXISTS (SELECT 1 FROM scan_runs WHERE folder_id IS NULL AND status = 'completed'"
                "   AND finished_at > now() - make_interval(days => :d))"
                " OR EXISTS (SELECT 1 FROM scan_runs WHERE status = 'running')"
                " OR EXISTS (SELECT 1 FROM jobs WHERE job_type = 'scan_library'"
                "   AND status IN ('queued', 'running'))"
                " OR EXISTS (SELECT 1 FROM scan_runs WHERE folder_id IS NULL"
                "   AND started_at > now() - interval '24 hours')"
            ),
            {"d": interval_days},
        )
    ).scalar_one()
    if blocked:
        return False
    await enqueue(conn, "scan_library", "library")  # no scan_run_id: the job makes the row
    return True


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
        raise ScanConflict(await running_scan_id(conn))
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
