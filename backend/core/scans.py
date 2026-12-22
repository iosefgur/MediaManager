"""Starting a scan (used by the `startScan` operation, the weekly schedule and the `scan` command).

Every scan reads one source (docs/architecture.md, "Scans: schedule and report"). A scan of every
source is a row for the first source in use plus the job's list of the others (`source_ids`).
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.core.jobs import enqueue
from backend.core.serialize import SCAN_COLUMNS


class ScanConflict(Exception):
    """A scan job is already queued or running. `scan_id` is the running scan, or None if the job is
    only queued (for example by the weekly schedule)."""

    def __init__(self, scan_id: int | None = None) -> None:
        super().__init__(scan_id)
        self.scan_id = scan_id


class NoSuchFolder(Exception):
    """Unknown folder, or one of a removed source."""


class NoSuchSource(Exception):
    """Unknown or removed source."""


class SourceMismatch(Exception):
    """`source_id` and the folder's source differ."""


class SourceUnavailable(Exception):
    """The source has no path yet."""


class NoSource(Exception):
    """No source is in use."""


# Scan jobs that block a new request: the schedule and requests (`library`), and a new or changed
# source (`source:<id>`). The watcher's folder scans (`folder:...`) do not.
_LIVE_SCAN_JOB = (
    "SELECT 1 FROM jobs WHERE job_type = 'scan_library' AND status IN ('queued', 'running')"
    " AND (dedupe_key = 'library' OR dedupe_key LIKE 'source:%')"
)


async def running_scan_id(conn: AsyncConnection) -> int | None:
    """The scan in progress, or None (a scan may be queued but not started)."""
    return (
        await conn.execute(text("SELECT id FROM scan_runs WHERE status = 'running' ORDER BY id LIMIT 1"))
    ).scalar()


async def queue_scheduled_scan(conn: AsyncConnection, interval_days: int) -> bool:
    """Queue the weekly scan if a source is due (docs/architecture.md, "Scans: schedule and report").

    A source in use with a path is due when it has no completed whole scan in the last
    `interval_days` and no whole scan of any status started in the last 24 hours (a failing scan is
    tried once a day). Nothing is queued while a scan runs or any `scan_library` job is live (that
    would make it run again). One job covers every due source, in ID order. Returns True if queued."""
    await conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('scan_schedule'))"))
    busy = (
        await conn.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM scan_runs WHERE status = 'running')"
                " OR EXISTS (SELECT 1 FROM jobs WHERE job_type = 'scan_library'"
                "   AND status IN ('queued', 'running'))"
            )
        )
    ).scalar_one()
    if busy:
        return False
    due = list(
        (
            await conn.execute(
                text(
                    "SELECT s.id FROM sources s WHERE s.removed_at IS NULL AND s.path IS NOT NULL"
                    " AND NOT EXISTS (SELECT 1 FROM scan_runs r WHERE r.source_id = s.id"
                    "   AND r.folder_id IS NULL AND r.status = 'completed'"
                    "   AND r.finished_at > now() - make_interval(days => :d))"
                    " AND NOT EXISTS (SELECT 1 FROM scan_runs r WHERE r.source_id = s.id"
                    "   AND r.folder_id IS NULL AND r.started_at > now() - interval '24 hours')"
                    " ORDER BY s.id"
                ),
                {"d": interval_days},
            )
        ).scalars()
    )
    if not due:
        return False
    await enqueue(conn, "scan_library", "library", payload={"source_ids": due})  # the job makes the rows
    return True


async def start_scan(
    conn: AsyncConnection,
    folder_id: int | None,
    allow_mass_missing: bool,
    user_id: int | None,
    source_id: int | None = None,
) -> dict:
    """Return the scan row to follow.

    No `source_id` and no `folder_id`: every source in use, the first now and the rest by the job.
    `source_id`: that whole source. `folder_id`: that folder in its source (a `source_id` that does
    not match is `SourceMismatch`). A scan running or any scan job queued is `ScanConflict`. A
    `running` row with no live scan job is stuck: a job is queued to resume it and it is returned."""
    target: int | None = source_id
    if folder_id is not None:
        row = (
            await conn.execute(
                text(
                    "SELECT f.source_id, s.removed_at IS NULL AS in_use FROM folders f"
                    " JOIN sources s ON s.id = f.source_id WHERE f.id = :i"
                ),
                {"i": folder_id},
            )
        ).first()
        if row is None or not row.in_use:
            raise NoSuchFolder
        if source_id is not None and source_id != row.source_id:
            raise SourceMismatch
        target = row.source_id
    others: list[int] = []
    if target is not None:
        src = (
            await conn.execute(
                text(
                    "SELECT path IS NOT NULL AS has_path, removed_at IS NULL AS in_use"
                    " FROM sources WHERE id = :i"
                ),
                {"i": target},
            )
        ).first()
        if src is None or not src.in_use:
            raise NoSuchSource
        if not src.has_path:
            raise SourceUnavailable
    else:
        rows = await conn.execute(text("SELECT id FROM sources WHERE removed_at IS NULL ORDER BY id"))
        in_use = list(rows.scalars())
        if not in_use:
            raise NoSource
        target, others = in_use[0], in_use[1:]
    if (await conn.execute(text(_LIVE_SCAN_JOB))).first():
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
                "INSERT INTO scan_runs (source_id, folder_id, started_by, allow_mass_missing)"
                f" VALUES (:s, :f, :u, :m) RETURNING {SCAN_COLUMNS}"
            ),
            {"s": target, "f": folder_id, "u": user_id, "m": allow_mass_missing},
        )
    ).mappings().one()
    payload: dict = {"scan_run_id": row["id"]}
    if others:
        payload["source_ids"] = others
    single = source_id is not None and folder_id is None
    await enqueue(
        conn, "scan_library", f"source:{target}" if single else "library", payload=payload, created_by=user_id
    )
    return dict(row)


async def queue_source_scan(conn: AsyncConnection, source_id: int, user_id: int | None) -> int:
    """`createSource` and `updateSource`: a scan of one source, `source:<id>`; it runs after a scan
    in progress (the job runner takes one scan job at a time). Returns the job id."""
    return await enqueue(
        conn, "scan_library", f"source:{source_id}", payload={"source_ids": [source_id]}, created_by=user_id
    )


async def scan_pending(conn: AsyncConnection, source_id: int) -> bool:
    """A scan of the source runs or is queued: its row is running, or a live `scan_library` job will
    scan it (key `source:<id>` or `folder:<id>:...`, a request or the schedule that lists it)."""
    return bool(
        (
            await conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM scan_runs WHERE source_id = :s AND status = 'running')"
                    " OR EXISTS (SELECT 1 FROM jobs j WHERE j.job_type = 'scan_library'"
                    "   AND j.status IN ('queued', 'running') AND ("
                    "     j.dedupe_key = 'source:' || :s OR j.dedupe_key LIKE 'folder:' || :s || ':%'"
                    "     OR (jsonb_typeof(j.payload -> 'source_ids') = 'array'"
                    "         AND (j.payload -> 'source_ids') @> to_jsonb(CAST(:s AS bigint)))"
                    "     OR EXISTS (SELECT 1 FROM scan_runs r WHERE r.source_id = :s"
                    "         AND jsonb_typeof(j.payload -> 'scan_run_id') = 'number'"
                    "         AND r.id = (j.payload ->> 'scan_run_id')::bigint)))"
                ),
                {"s": source_id},
            )
        ).scalar_one()
    )
