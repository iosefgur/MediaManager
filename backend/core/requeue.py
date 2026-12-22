"""Queue the previews and AI jobs a photo is missing (database only, never the files).

Used by the `requeue` command and when a removed source comes back: its photos already have their
results, so only what is missing is queued (docs/architecture.md, "Sources", Visibility).
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.core.jobs import enqueue
from backend.core.visibility import visible_file

REQUEUE_BATCH = 500
AI_JOB_TYPES = ("detect_faces", "embed_image", "describe_image")  # as backend.core.handlers.AI_JOBS
_PREVIEW_CANDIDATES = """
    SELECT a.id FROM assets a
    WHERE a.previews_at IS NULL
      AND (SELECT j.status || ':' || coalesce(j.error_code, '') FROM jobs j
           WHERE j.job_type = 'make_previews' AND j.asset_id = a.id ORDER BY j.id DESC LIMIT 1)
          IN ('failed:file_missing', 'failed:library_unavailable')
      AND EXISTS (SELECT 1 FROM asset_files f WHERE f.asset_id = a.id AND f.missing_since IS NULL)
      AND a.id > :after ORDER BY a.id LIMIT :n"""
# Finished jobs are deleted after 7 days (runner.py), so "no job row" does not mean "never
# processed" and an old failure row does not mean "still broken". Each query checks the result.
_METADATA_CANDIDATES = """
    SELECT a.id FROM assets a
    WHERE (SELECT j.status || ':' || coalesce(j.error_code, '') FROM jobs j
           WHERE j.job_type = 'extract_metadata' AND j.asset_id = a.id ORDER BY j.id DESC LIMIT 1)
          = 'failed:unreadable'
      AND NOT coalesce(a.metadata_at > (SELECT j.finished_at FROM jobs j
           WHERE j.job_type = 'extract_metadata' AND j.asset_id = a.id ORDER BY j.id DESC LIMIT 1), false)
      AND EXISTS (SELECT 1 FROM asset_files f WHERE f.asset_id = a.id AND f.missing_since IS NULL)
      AND a.id > :after ORDER BY a.id LIMIT :n"""
# AI jobs: visible (not an [Originals] copy, source in use), previews exist, no job row, and no
# result row. A photo without faces leaves no result, and the three AI jobs are always queued
# together (make_previews, queue_visible_jobs), so an embedding shows that the photo went through
# the AI worker.
_AI_BASE = f"""
    SELECT a.id FROM assets a
    WHERE a.previews_at IS NOT NULL
      AND EXISTS (SELECT 1 FROM asset_files f WHERE f.asset_id = a.id AND {visible_file('f')})
      AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.asset_id = a.id AND j.job_type = :jt)
      {{result}}
      AND a.id > :after ORDER BY a.id LIMIT :n"""  # noqa: S608 - only fixed SQL fragments are interpolated, no user value
_EMBEDDED = "AND NOT EXISTS (SELECT 1 FROM asset_embeddings e WHERE e.asset_id = a.id)"
_AI_CANDIDATES = {
    "embed_image": _AI_BASE.format(result=_EMBEDDED),
    "describe_image": _AI_BASE.format(
        result=(
            "AND NOT EXISTS (SELECT 1 FROM asset_descriptions d"
            " WHERE d.asset_id = a.id AND d.source = 'ai')"
        )
    ),
    "detect_faces": _AI_BASE.format(
        result="AND NOT EXISTS (SELECT 1 FROM faces x WHERE x.asset_id = a.id) " + _EMBEDDED  # noqa: S608 - fixed fragments
    ),
}


async def requeue_missing(engine: AsyncEngine, dry_run: bool = False) -> dict[str, int]:
    """Queue the missing previews and AI jobs; returns the count per job type."""
    counts: dict[str, int] = {}
    plans = [("make_previews", _PREVIEW_CANDIDATES, {}), ("extract_metadata", _METADATA_CANDIDATES, {})] + [
        (jt, _AI_CANDIDATES[jt], {"jt": jt}) for jt in AI_JOB_TYPES
    ]
    for job_type, sql, extra in plans:
        total, after = 0, 0
        while True:
            async with engine.begin() as conn:
                ids = (
                    await conn.execute(text(sql), {"after": after, "n": REQUEUE_BATCH, **extra})
                ).scalars().all()
                if not ids:
                    break
                if not dry_run:
                    for asset_id in ids:
                        await enqueue(conn, job_type, f"asset:{asset_id}", asset_id)
            total += len(ids)
            after = ids[-1]
        counts[job_type] = total
    return counts
