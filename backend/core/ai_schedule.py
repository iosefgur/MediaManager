"""Scheduled AI housekeeping on the NAS: grouping faces and trimming cached search queries.

docs/architecture.md, "AI worker" (Grouping) and "AI rules" (Text search).
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.core.jobs import enqueue
from backend.core.visibility import visible_file

KEEP_QUERY_EMBEDDINGS = 5000

_NEW_FACES_SQL = f"""
SELECT EXISTS (
  SELECT 1 FROM faces f JOIN assets a ON a.id = f.asset_id
  WHERE f.model_id = (SELECT id FROM ai_models WHERE kind = 'face' AND is_active)
    AND f.decided_by IS NULL AND a.asset_type = 'image'
    AND EXISTS (SELECT 1 FROM asset_files vf WHERE vf.asset_id = a.id AND {visible_file('vf')})
    AND f.created_at > greatest(
          coalesce((SELECT max(started_at) FROM jobs WHERE job_type = 'cluster_faces' AND status = 'done'),
                   '-infinity'),
          coalesce((SELECT max(created_at) FROM face_clusters), '-infinity')))
"""  # noqa: S608 - only fixed SQL fragments are interpolated, no user value


async def queue_cluster_faces(engine: AsyncEngine) -> bool:
    """Queue one `cluster_faces` job if none is live and undecided faces were stored since the last run.

    A finished run is remembered by its job (kept 7 days) and by the groups it made, so a run that
    found no groups is repeated at most weekly. Returns whether a job was queued.
    """
    async with engine.begin() as conn:
        live = (
            await conn.execute(
                text(
                    "SELECT 1 FROM jobs WHERE job_type = 'cluster_faces'"
                    " AND status IN ('queued', 'running') LIMIT 1"
                )
            )
        ).first()
        if live is not None:
            return False
        if not (await conn.execute(text(_NEW_FACES_SQL))).scalar_one():
            return False
        await enqueue(conn, "cluster_faces", "library")
        return True


async def clean_query_embeddings(engine: AsyncEngine, keep: int = KEEP_QUERY_EMBEDDINGS) -> int:
    """Keep the `keep` most recently used search queries. Returns how many were deleted."""
    async with engine.begin() as conn:
        deleted = await conn.execute(
            text(
                "DELETE FROM query_embeddings q WHERE (q.model_id, q.query_key) IN ("
                " SELECT model_id, query_key FROM query_embeddings"
                " ORDER BY last_used_at DESC, query_key OFFSET :keep)"
            ),
            {"keep": keep},
        )
        return deleted.rowcount
