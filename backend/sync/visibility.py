"""Hidden photos (docs/architecture.md, "Hidden originals").

A photo is hidden when every one of its files is in an `[Originals]` folder (`asset_files.in_originals`,
a generated column: nothing here ever writes it). Hidden photos still get `extract_metadata` and
`make_previews`, but no AI job and no suggestion job: an original is a near-copy of its edited photo
and would double faces, people counts and questions.

When a photo becomes visible (a file moved out of `[Originals]`, a folder renamed outside the app, a
new copy in a visible folder), `queue_visible_jobs` queues the jobs it missed. Call it in the
transaction that changes the files.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

# Jobs a hidden photo must not get. `backend/core` queues the first three after `make_previews`
# (it must skip hidden photos, see `is_hidden`); the others are queued by their own triggers.
AI_JOBS = ("detect_faces", "embed_image", "describe_image")
SUGGEST_JOBS = ("suggest_people", "suggest_places")
HIDDEN_JOBS = AI_JOBS + SUGGEST_JOBS


async def is_hidden(conn: AsyncConnection, asset_id: int) -> bool:
    """True if the photo has files and all of them are in `[Originals]` folders (any status)."""
    return bool(
        (
            await conn.execute(
                text(
                    """SELECT EXISTS (SELECT 1 FROM asset_files WHERE asset_id = :a)
                          AND NOT EXISTS (
                              SELECT 1 FROM asset_files WHERE asset_id = :a AND NOT in_originals)"""
                ),
                {"a": asset_id},
            )
        ).scalar_one()
    )


async def queue_visible_jobs(conn: AsyncConnection, settings: Any, asset_id: int) -> list[str]:
    """Queue what a photo missed while it was hidden. Returns the job types queued.

    - `detect_faces`, `embed_image`, `describe_image`: only if previews exist (otherwise
      `make_previews` queues them when it finishes) and `enqueue_ai_jobs` is on.
    - `suggest_people`: only if the photo already has faces (new faces queue it themselves).
    - `suggest_places`: only if the photo has a date of day precision or finer; one job per day.
    """
    row = (
        (
            await conn.execute(
                text(
                    """SELECT previews_at IS NOT NULL AS has_previews, taken_at, taken_precision,
                              EXISTS (SELECT 1 FROM faces WHERE asset_id = :a) AS has_faces
                       FROM assets WHERE id = :a"""
                ),
                {"a": asset_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return []
    queued: list[str] = []
    if row["has_previews"] and getattr(settings, "enqueue_ai_jobs", True):
        for job in AI_JOBS:
            await _enqueue(conn, job, f"asset:{asset_id}", asset_id)
            queued.append(job)
    if row["has_faces"]:
        await _enqueue(conn, "suggest_people", f"asset:{asset_id}", asset_id)
        queued.append("suggest_people")
    if row["taken_at"] is not None and row["taken_precision"] in ("day", "minute", "second"):
        day = row["taken_at"].date().isoformat()
        await _enqueue(conn, "suggest_places", f"day:{day}", None, f'{{"day": "{day}"}}')
        queued.append("suggest_places")
    return queued


async def _enqueue(
    conn: AsyncConnection, job_type: str, key: str, asset_id: int | None, payload: str = "{}"
) -> None:
    await conn.execute(
        text("SELECT enqueue_job(:t, :k, CAST(:a AS bigint), CAST(:p AS jsonb))"),
        {"t": job_type, "k": key, "a": asset_id, "p": payload},
    )


async def on_files_changed(conn: AsyncConnection, settings: Any, asset_id: int, was_hidden: bool) -> bool:
    """Call after a file of the photo was added or moved, with `is_hidden` as it was before.

    Returns True if the photo became visible and its jobs were queued.
    """
    if was_hidden and not await is_hidden(conn, asset_id):
        await queue_visible_jobs(conn, settings, asset_id)
        return True
    return False
