"""System: health, status, live events, scans and jobs."""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import Query, Request, WebSocket, WebSocketDisconnect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.api.common import (
    Body,
    Id,
    PathId,
    QueryId,
    audit,
    decode_cursor,
    encode_cursor,
    fingerprint,
)
from backend.api.errors import ApiError
from backend.api.filters import AssetFilter, build_where
from backend.api.guard import Config, Engine, User, new_router, role, session_user
from backend.api.selection import Selection, resolve_selection
from backend.core.events import CLOSE, publish, publish_asset_changes
from backend.core.jobs import WRITE_JOB_TYPES, enqueue
from backend.core.scans import (
    NoSource,
    NoSuchFolder,
    NoSuchSource,
    ScanConflict,
    SourceMismatch,
    SourceUnavailable,
    running_scan_id,
    start_scan,
)
from backend.core.serialize import JOB_COLUMNS, SCAN_COLUMNS, iso, job_dict, scan_dict
from backend.core.visibility import visible_file

router = new_router()
WEBSOCKET_ROLES = {"/events": "member"}  # checked in the socket itself, see docs/events.md

JobType = Literal[
    "move_files", "undo_file_batch", "extract_metadata", "make_previews", "derive_tags", "write_xmp",
    "suggest_people", "suggest_groups", "suggest_places", "scan_library", "embed_text", "answer_question",
    "detect_faces", "embed_image", "cluster_faces", "describe_image", "make_playback", "borrow_from_photos",
    "sample_video_frames", "detect_video_faces",
]
JobStatus = Literal["queued", "running", "done", "failed", "cancelled"]
Cursor = Annotated[str | None, Query(max_length=2000)]
Limit = Annotated[int, Query(ge=1, le=500)]


@router.get("/health", operation_id="getHealth", **role("public"))
async def get_health() -> dict:
    return {"status": "ok"}


@router.get("/status", operation_id="getStatus", **role("member"))
async def get_status(user: User, request: Request) -> dict:
    return await request.app.state.status.get()


# ---- Scans


class StartScanBody(Body):
    source_id: Id | None = None
    folder_id: Id | None = None
    allow_mass_missing: bool = False


@router.get("/scans", operation_id="listScans", **role("admin"))
async def list_scans(
    user: User, engine: Engine, source_id: QueryId = None, cursor: Cursor = None, limit: Limit = 100
) -> dict:
    fp = fingerprint("scans", source_id)
    after = decode_cursor(cursor, fp, "none")
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    f"SELECT {SCAN_COLUMNS} FROM scan_runs WHERE id < :after"
                    " AND (CAST(:src AS bigint) IS NULL OR source_id = :src)"
                    " ORDER BY id DESC LIMIT :lim"
                ),
                {"after": after[1] if after else 2**62, "lim": limit + 1, "src": source_id},
            )
        ).mappings().all()
        page = rows[:limit]
        found = await _scan_photo_counts(conn, user, [r["id"] for r in page if r["status"] != "running"])
        counted = {
            r["id"] for r in (
                await conn.execute(
                    text("SELECT id FROM scan_runs WHERE id = ANY(:ids) AND photos_recorded"),
                    {"ids": [r["id"] for r in page]},
                )
            ).mappings()
        }
    items = []
    for r in page:
        item = scan_dict(r)
        known = r["status"] != "running" and r["id"] in counted
        added, changed, v_added, v_changed = found.get(r["id"], (0, 0, 0, 0))
        item["photos_added"] = added if known else None
        item["photos_changed"] = changed if known else None
        item["videos_added"] = v_added if known else None
        item["videos_changed"] = v_changed if known else None
        items.append(item)
    return {
        "items": items,
        "next_cursor": encode_cursor(fp, None, page[-1]["id"]) if len(rows) > limit else None,
    }


async def _scan_photo_counts(conn, user, scan_ids: list[int]) -> dict[int, tuple[int, int, int, int]]:
    """Visible photos and videos (default filter) each scan added and changed, counted now, with the
    videos among them: (added, changed, videos added, videos changed)."""
    if not scan_ids:
        return {}
    where, p = await build_where(conn, AssetFilter(), user)
    rows = await conn.execute(
        text(
            "SELECT sa.scan_run_id AS id,"
            " count(*) FILTER (WHERE sa.kind = 'added') AS added,"
            " count(*) FILTER (WHERE sa.kind = 'changed') AS changed,"
            " count(*) FILTER (WHERE sa.kind = 'added' AND a.asset_type = 'video') AS v_added,"
            " count(*) FILTER (WHERE sa.kind = 'changed' AND a.asset_type = 'video') AS v_changed"
            " FROM scan_assets sa JOIN assets a ON a.id = sa.asset_id"
            " LEFT JOIN user_asset_state us ON us.asset_id = a.id AND us.user_id = :uid"
            f" WHERE sa.scan_run_id = ANY(:scan_ids) AND {' AND '.join(where)} GROUP BY sa.scan_run_id"
        ),
        {**p, "scan_ids": scan_ids},
    )
    return {r.id: (r.added, r.changed, r.v_added, r.v_changed) for r in rows}


_PROCESSING_JOBS = (
    "extract_metadata", "make_previews", "derive_tags", "detect_faces", "embed_image", "suggest_people",
)


@router.get("/scans/report", operation_id="getScanReport", **role("member"))
async def get_scan_report(
    user: User, engine: Engine, after: Annotated[int | None, Query(ge=0, le=2**63 - 1)] = None
) -> dict:
    async with engine.connect() as conn:
        through = (
            await conn.execute(text("SELECT max(id) FROM scan_runs WHERE status <> 'running'"))
        ).scalar()
        if after is None:
            after = max(through - 1, 0) if through is not None else 0
        added = changed = processing = v_added = v_changed = 0
        by_source: list[dict] = []
        if through is not None and after < through:
            where, p = await build_where(
                conn, AssetFilter(found_by_scans={"after": after, "through": through}), user
            )
            added_rows = (
                "EXISTS (SELECT 1 FROM scan_assets sb WHERE sb.asset_id = a.id AND sb.kind = 'added'"
                " AND sb.scan_run_id > :scan_after AND sb.scan_run_id <= :scan_through)"
            )
            row = (
                await conn.execute(
                    text(
                        f"SELECT src, count(*) FILTER (WHERE k = 'added') AS added,"
                        f" count(*) FILTER (WHERE k = 'changed') AS changed,"
                        f" count(*) FILTER (WHERE k = 'added' AND vid) AS v_added,"
                        f" count(*) FILTER (WHERE k = 'changed' AND vid) AS v_changed,"
                        f" count(*) FILTER (WHERE busy) AS busy FROM ("
                        f"SELECT CASE WHEN {added_rows} THEN 'added' ELSE 'changed' END AS k,"
                        " (a.asset_type = 'video') AS vid,"
                        " (SELECT r.source_id FROM scan_assets sr JOIN scan_runs r ON r.id = sr.scan_run_id"
                        "  WHERE sr.asset_id = a.id AND sr.scan_run_id > :scan_after"
                        "  AND sr.scan_run_id <= :scan_through"
                        "  ORDER BY (sr.kind = 'added') DESC, sr.scan_run_id LIMIT 1) AS src,"
                        " EXISTS (SELECT 1 FROM jobs j WHERE j.asset_id = a.id"
                        "  AND j.job_type = ANY(:busy_types) AND j.status IN ('queued', 'running')) AS busy"
                        " FROM assets a LEFT JOIN user_asset_state us"
                        "  ON us.asset_id = a.id AND us.user_id = :uid"
                        f" WHERE {' AND '.join(where)}) x GROUP BY src ORDER BY src"
                    ),
                    {**p, "busy_types": list(_PROCESSING_JOBS)},
                )
            ).all()
            for r in row:
                added, changed, processing = added + r.added, changed + r.changed, processing + r.busy
                v_added, v_changed = v_added + r.v_added, v_changed + r.v_changed
                if r.added or r.changed:
                    by_source.append(
                        {
                            "source_id": r.src,
                            "photos_added": r.added,
                            "photos_changed": r.changed,
                            "videos_added": r.v_added,
                            "videos_changed": r.v_changed,
                        }
                    )
        last_full = (
            await conn.execute(
                text(
                    # the oldest, over the sources in use, of each one's newest completed whole scan;
                    # null if one of them never completed one (or none is in use)
                    "SELECT CASE WHEN count(*) = 0 OR count(*) FILTER (WHERE last IS NULL) > 0 THEN NULL"
                    " ELSE min(last) END FROM (SELECT (SELECT max(r.finished_at) FROM scan_runs r"
                    "  WHERE r.source_id = s.id AND r.folder_id IS NULL AND r.status = 'completed') AS last"
                    " FROM sources s WHERE s.removed_at IS NULL) x"
                )
            )
        ).scalar()
        running = (
            await conn.execute(
                text(f"SELECT {SCAN_COLUMNS} FROM scan_runs WHERE status = 'running' ORDER BY id LIMIT 1")
            )
        ).mappings().first()
        queued = running is None and (
            await conn.execute(
                text(
                    "SELECT 1 FROM jobs WHERE job_type = 'scan_library'"
                    " AND (dedupe_key = 'library' OR dedupe_key LIKE 'source:%') AND status = 'queued'"
                )
            )
        ).first() is not None
    return {
        "after_scan_id": after,
        "through_scan_id": through,
        "photos_added": added,
        "photos_changed": changed,
        "videos_added": v_added,
        "videos_changed": v_changed,
        "by_source": by_source,
        "photos_processing": processing,
        "last_full_scan_at": iso(last_full),
        "running": None if running is None else scan_dict(running),
        "queued": queued,
    }


@router.post("/scans", operation_id="startScan", status_code=202, **role("member"))
async def start_scan_endpoint(body: StartScanBody, user: User, engine: Engine) -> dict:
    """Creates the `scan_runs` row and queues `scan_library` with `payload.scan_run_id` (and the
    other sources, for a scan of every source). A member may start every source or one whole source,
    without `allow_mass_missing`."""
    if not user.is_admin and (body.folder_id is not None or body.allow_mass_missing):
        raise ApiError(403, "forbidden", "members may only check whole sources")
    try:
        async with engine.begin() as conn:
            row = await start_scan(conn, body.folder_id, body.allow_mass_missing, user.id, body.source_id)
            await audit(conn, user.id, "scan.start", "scan", row["id"])
            scan = scan_dict(row)
            await publish(conn, "scan.changed", scan)
    except NoSuchFolder:
        raise ApiError(404, "not_found", "no such folder") from None
    except NoSuchSource:
        raise ApiError(404, "not_found", "no such source") from None
    except SourceMismatch:
        raise ApiError(422, "validation_failed", "the folder is not in this source") from None
    except SourceUnavailable:
        raise ApiError(409, "library_unavailable", "the source has no folder yet") from None
    except NoSource:
        raise ApiError(409, "conflict", "no source folder is in use") from None
    except ScanConflict as exc:
        raise _already_running(exc.scan_id) from None
    except IntegrityError:  # two starts at once
        async with engine.connect() as conn:
            scan_id = await running_scan_id(conn)
        raise _already_running(scan_id) from None
    return scan


def _already_running(scan_id: int | None) -> ApiError:
    return ApiError(
        409, "already_running", "a scan is already running", details={"scan_id": scan_id}
    )


@router.get("/scans/{id}/issues", operation_id="listScanIssues", **role("admin"))
async def list_scan_issues(
    id: PathId, user: User, engine: Engine, cursor: Cursor = None, limit: Limit = 100
) -> dict:
    fp = fingerprint("issues", id)
    after = decode_cursor(cursor, fp, "none")
    async with engine.connect() as conn:
        if (await conn.execute(text("SELECT 1 FROM scan_runs WHERE id = :id"), {"id": id})).first() is None:
            raise ApiError(404, "not_found", "no such scan")
        rows = (
            await conn.execute(
                text(
                    "SELECT id, relative_path, code, detail FROM scan_issues"
                    " WHERE scan_run_id = :s AND id > :after ORDER BY id LIMIT :lim"
                ),
                {"s": id, "after": after[1] if after else 0, "lim": limit + 1},
            )
        ).mappings().all()
    page = rows[:limit]
    return {
        "items": [
            {"relative_path": r["relative_path"], "code": r["code"], "detail": r["detail"]}
            for r in page
        ],
        "next_cursor": encode_cursor(fp, None, page[-1]["id"]) if len(rows) > limit else None,
    }


# ---- Jobs


# One rule for "failed jobs that still count", used by the summary and the list. A failed
# job is left out when (1) a newer job row with the same type and key exists, or (2) its
# photo got the result after the failure (make_previews -> assets.previews_at,
# extract_metadata -> assets.metadata_at, embed_image -> asset_embeddings.created_at,
# detect_video_faces -> assets.video_faces_at).
# Joins and anti-joins, not correlated subqueries per row (those took minutes).
LIVE_FAILED_FROM = (
    "jobs j"
    " LEFT JOIN assets a ON a.id = j.asset_id"
    " LEFT JOIN (SELECT asset_id, max(created_at) AS at FROM asset_embeddings"
    "  GROUP BY asset_id) e ON e.asset_id = j.asset_id"
    " WHERE j.status = 'failed'"
    " AND NOT EXISTS (SELECT 1 FROM jobs n WHERE n.job_type = j.job_type"
    "  AND n.dedupe_key = j.dedupe_key AND n.id > j.id)"
    " AND NOT coalesce(j.job_type = 'make_previews' AND a.previews_at > j.finished_at, false)"
    " AND NOT coalesce(j.job_type = 'extract_metadata' AND a.metadata_at > j.finished_at, false)"
    " AND NOT coalesce(j.job_type = 'embed_image' AND e.at > j.finished_at, false)"
    " AND NOT coalesce(j.job_type = 'detect_video_faces' AND a.video_faces_at > j.finished_at, false)"
)

JOB_SUMMARY_SQL = (
    "SELECT t.job_type, t.executor, coalesce(c.queued, 0) AS queued,"
    " coalesce(c.running, 0) AS running, coalesce(f.failed, 0) AS failed"
    " FROM job_types t"
    " LEFT JOIN (SELECT job_type,"
    "  count(*) FILTER (WHERE status = 'queued') AS queued,"
    "  count(*) FILTER (WHERE status = 'running') AS running"
    "  FROM jobs WHERE status IN ('queued', 'running') GROUP BY job_type) c USING (job_type)"
    f" LEFT JOIN (SELECT j.job_type, count(*) AS failed FROM {LIVE_FAILED_FROM}"
    "  GROUP BY j.job_type) f USING (job_type)"
    " ORDER BY t.job_type"
)


@router.get("/jobs/summary", operation_id="getJobSummary", **role("member"))
async def get_job_summary(user: User, engine: Engine) -> dict:
    # begin(): the timeout is transaction-local (set_config(..., true)), so it never
    # stays on the pooled connection.
    async with engine.begin() as conn:
        await conn.execute(text("SELECT set_config('statement_timeout', '10s', true)"))
        rows = await conn.execute(text(JOB_SUMMARY_SQL))
        return {"items": [dict(r) for r in rows.mappings()]}


@router.get("/jobs", operation_id="listJobs", **role("admin"))
async def list_jobs(
    user: User,
    engine: Engine,
    status: JobStatus | None = None,
    job_type: JobType | None = None,
    cursor: Cursor = None,
    limit: Limit = 100,
) -> dict:
    fp = fingerprint("jobs", status, job_type)
    after = decode_cursor(cursor, fp, "none")
    # failed jobs that were replaced or whose result came later are not listed
    replaced_filter = (
        f" AND jobs.id IN (SELECT j.id FROM {LIVE_FAILED_FROM})" if status == "failed" else ""
    )
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    f"SELECT {JOB_COLUMNS} FROM jobs WHERE id < :after"
                    " AND (CAST(:status AS text) IS NULL OR status = :status)"
                    f"{replaced_filter}"
                    " AND (CAST(:jt AS text) IS NULL OR job_type = :jt)"
                    " ORDER BY id DESC LIMIT :lim"
                ),
                {
                    "after": after[1] if after else 2**62,
                    "status": status,
                    "jt": job_type,
                    "lim": limit + 1,
                },
            )
        ).mappings().all()
    page = rows[:limit]
    return {
        "items": [job_dict(r) for r in page],
        "next_cursor": encode_cursor(fp, None, page[-1]["id"]) if len(rows) > limit else None,
    }


@router.post("/jobs/{id}/retry", operation_id="retryJob", status_code=202, **role("admin"))
async def retry_job(id: PathId, user: User, engine: Engine, settings: Config) -> dict:
    async with engine.begin() as conn:
        job = (
            await conn.execute(
                text(
                    "SELECT job_type, dedupe_key, asset_id, payload, status FROM jobs"
                    " WHERE id = :id"
                ),
                {"id": id},
            )
        ).mappings().first()
        if job is None:
            raise ApiError(404, "not_found", "no such job")
        if job["status"] != "failed":
            raise ApiError(409, "conflict", "only a failed job can be queued again")
        if job["job_type"] in WRITE_JOB_TYPES and not settings.library_writable:
            raise ApiError(409, "library_read_only", "changes to the library are switched off")
        new_id = await enqueue(
            conn, job["job_type"], job["dedupe_key"], job["asset_id"], job["payload"],
            created_by=user.id,
        )
        await audit(conn, user.id, "job.retry", "job", id, {"new_job_id": new_id})
    return {"job_id": new_id}


class ReprocessBody(Body):
    job_type: Literal[
        "extract_metadata", "make_previews", "make_playback", "derive_tags", "suggest_places",
        "detect_faces", "detect_video_faces", "embed_image", "describe_image",
    ]
    selection: Selection
    provider: Literal["local", "gemini"] = "local"


@router.post("/jobs/reprocess", operation_id="reprocessAssets", status_code=202, **role("admin"))
async def reprocess_assets(body: ReprocessBody, user: User, engine: Engine) -> dict:
    """`make_playback` and `detect_video_faces` are built so far: the other job types answer 422
    `validation_failed`."""
    if body.job_type not in ("make_playback", "detect_video_faces"):
        raise ApiError(422, "validation_failed", "this job type cannot be run again from here yet")
    if body.job_type == "detect_video_faces":
        return await _reprocess_video_faces(body, user, engine)
    async with engine.begin() as conn:
        ids = await resolve_selection(conn, body.selection, user)
        videos = list(
            (
                await conn.execute(
                    text(
                        "SELECT id FROM assets WHERE id = ANY(CAST(:ids AS bigint[]))"
                        " AND asset_type = 'video' ORDER BY id"
                    ),
                    {"ids": ids},
                )
            ).scalars()
        )
        if videos:  # the copy is pending until the new one is made, also after a failure
            await conn.execute(
                text(
                    "UPDATE assets SET playback_at = NULL, playback_error = NULL"
                    " WHERE id = ANY(CAST(:ids AS bigint[]))"
                ),
                {"ids": videos},
            )
            for asset_id in videos:
                await enqueue(conn, "make_playback", f"asset:{asset_id}", asset_id, created_by=user.id)
            await publish_asset_changes(conn, videos, ["playback"])
    return {"matched": len(ids), "changed": len(videos), "skipped": len(ids) - len(videos)}


async def _reprocess_video_faces(body: ReprocessBody, user, engine) -> dict:
    """The trial of faces in videos and its re-runs: `sample_video_frames` for each video that is not
    hidden, has a ready playback copy and has neither job queued or running. Images, hidden videos,
    videos without a ready copy and videos in progress are counted in `skipped`. Faces already found
    stay until the new result is stored."""
    async with engine.begin() as conn:
        ids = await resolve_selection(conn, body.selection, user)
        videos = list(
            (
                await conn.execute(
                    text(
                        "SELECT a.id FROM assets a WHERE a.id = ANY(CAST(:ids AS bigint[]))"  # noqa: S608
                        " AND a.asset_type = 'video' AND a.playback_at IS NOT NULL"
                        " AND EXISTS (SELECT 1 FROM asset_files vf WHERE vf.asset_id = a.id"
                        f"  AND vf.status = 'present' AND {visible_file('vf')})"
                        " AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.asset_id = a.id"
                        "  AND j.status IN ('queued', 'running')"
                        "  AND j.job_type IN ('sample_video_frames', 'detect_video_faces'))"
                        " ORDER BY a.id"
                    ),
                    {"ids": ids},
                )
            ).scalars()
        )
        for asset_id in videos:
            await enqueue(conn, "sample_video_frames", f"asset:{asset_id}", asset_id, created_by=user.id)
    return {"matched": len(ids), "changed": len(videos), "skipped": len(ids) - len(videos)}


# ---- Live events (docs/events.md)

_AUTH_TIMEOUT = 5.0
_RECHECK_SECONDS = 30.0


MAX_CLIENT_MESSAGE = 4096  # bytes


async def events_socket(websocket: WebSocket) -> None:
    app = websocket.app
    await websocket.accept()
    try:
        raw = await asyncio.wait_for(websocket.receive_text(), _AUTH_TIMEOUT)
        if len(raw.encode()) > MAX_CLIENT_MESSAGE:
            with contextlib.suppress(RuntimeError):
                await websocket.close(code=1009)
            return
        message = json.loads(raw)
        token = message.get("token") if message.get("type") == "auth" else None
        user = (
            await session_user(app.state.engine, app.state.settings, token)
            if isinstance(token, str) and len(token) < 500
            else None
        )
    except (TimeoutError, ValueError, AttributeError, WebSocketDisconnect, RuntimeError):
        user = None
    if user is None:
        with contextlib.suppress(RuntimeError):
            await websocket.close(code=4401)
        return

    sub = app.state.hub.subscribe(user.id, user.is_admin)
    sender = asyncio.create_task(_send_events(websocket, sub, app, token))
    try:
        await websocket.send_text(
            json.dumps({"type": "ready", "at": _now(), "data": await app.state.status.get()})
        )
        while True:  # the client sends nothing more; this notices that it left
            raw = await websocket.receive_text()
            if len(raw.encode()) > MAX_CLIENT_MESSAGE:
                await websocket.close(code=1009)  # docs/events.md: a client sends nothing but auth
                break
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        sender.cancel()
        app.state.hub.unsubscribe(sub)


def _now() -> str:
    return iso(datetime.now(UTC)) or ""


async def _send_events(websocket: WebSocket, sub, app, token: str) -> None:
    try:
        while True:
            try:
                message = await asyncio.wait_for(sub.queue.get(), _RECHECK_SECONDS)
                if message == CLOSE:
                    await websocket.close(code=1001)
                    return
                await websocket.send_text(message)
            except TimeoutError:  # a quiet moment: is the session still valid?
                if await session_user(app.state.engine, app.state.settings, token) is None:
                    await websocket.close(code=4401)
                    return
    except (WebSocketDisconnect, RuntimeError):
        return
