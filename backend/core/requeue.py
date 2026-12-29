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
    WHERE a.previews_at IS NOT NULL AND a.asset_type = 'image'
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
# Videos (docs/architecture.md, "Videos"): metadata or poster frame never made, no damaged-picture
# mark, no live job of that type, a file still there. Installing ffmpeg and restarting heals them.
_VIDEO_HEAL = """
    SELECT a.id FROM assets a
    WHERE a.asset_type = 'video' AND a.{column} IS NULL AND a.read_error IS NULL
      AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.asset_id = a.id AND j.job_type = '{job}'
                      AND j.status IN ('queued', 'running'))
      AND EXISTS (SELECT 1 FROM asset_files f WHERE f.asset_id = a.id AND f.missing_since IS NULL)
      AND a.id > :after ORDER BY a.id LIMIT :n"""
# Playback copies (0018): neither made nor failed, no live job, a file still there. This is also the
# backfill of the videos imported before the copies existed.
_PLAYBACK_HEAL = """
    SELECT a.id FROM assets a
    WHERE a.asset_type = 'video' AND a.playback_at IS NULL AND a.playback_error IS NULL
      AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.asset_id = a.id AND j.job_type = 'make_playback'
                      AND j.status IN ('queued', 'running'))
      AND EXISTS (SELECT 1 FROM asset_files f WHERE f.asset_id = a.id AND f.missing_since IS NULL)
      AND a.id > :after ORDER BY a.id LIMIT :n"""
# Faces in videos (`MM_VIDEO_FACES=on`): a visible video with a playback copy, its faces never looked
# for, and no live sample or detect job. A video whose last sampling found no frame at all
# (`cannot_sample`) is not tried again at every start.
_SAMPLE_HEAL = f"""
    SELECT a.id FROM assets a
    WHERE a.asset_type = 'video' AND a.playback_at IS NOT NULL AND a.video_faces_at IS NULL
      AND EXISTS (SELECT 1 FROM asset_files f WHERE f.asset_id = a.id AND f.status = 'present'
                  AND {visible_file('f')})
      AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.asset_id = a.id AND j.status IN ('queued', 'running')
                      AND j.job_type IN ('sample_video_frames', 'detect_video_faces'))
      AND coalesce((SELECT j.error_code FROM jobs j WHERE j.asset_id = a.id
                    AND j.job_type = 'sample_video_frames' ORDER BY j.id DESC LIMIT 1)
                   IS DISTINCT FROM 'cannot_sample', true)
      AND a.id > :after ORDER BY a.id LIMIT :n"""  # noqa: S608 - fixed SQL fragments only
_VIDEO_PLANS = [
    ("extract_metadata", _VIDEO_HEAL.format(column="metadata_at", job="extract_metadata")),
    ("make_previews", _VIDEO_HEAL.format(column="previews_at", job="make_previews")),
    ("make_playback", _PLAYBACK_HEAL),
]


async def _run_plans(engine: AsyncEngine, plans: list, dry_run: bool) -> dict[str, int]:
    counts: dict[str, int] = {}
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
        counts[job_type] = counts.get(job_type, 0) + total
    return counts


async def requeue_missing(
    engine: AsyncEngine, dry_run: bool = False, *, videos: bool = True, video_faces: bool = False
) -> dict[str, int]:
    """Queue the missing previews and AI jobs; returns the count per job type.

    Videos never get AI jobs. `videos` says whether ffmpeg and ffprobe work: only then are videos
    missing metadata or a poster frame queued (otherwise the jobs would only fail again).
    """
    plans = [("make_previews", _PREVIEW_CANDIDATES, {}), ("extract_metadata", _METADATA_CANDIDATES, {})] + [
        (jt, _AI_CANDIDATES[jt], {"jt": jt}) for jt in AI_JOB_TYPES
    ]
    if videos:
        plans += [(jt, sql, {}) for jt, sql in _VIDEO_PLANS]
        if video_faces:
            plans.append(("sample_video_frames", _SAMPLE_HEAL, {}))
    return await _run_plans(engine, plans, dry_run)


async def requeue_videos(
    engine: AsyncEngine, dry_run: bool = False, *, video_faces: bool = False
) -> dict[str, int]:
    """At start, once ffmpeg and ffprobe work: videos missing metadata or a poster frame, and only those
    (and, with `MM_VIDEO_FACES=on`, the videos whose faces were never looked for)."""
    plans = [(jt, sql, {}) for jt, sql in _VIDEO_PLANS]
    if video_faces:
        plans.append(("sample_video_frames", _SAMPLE_HEAL, {}))
    return await _run_plans(engine, plans, dry_run)
