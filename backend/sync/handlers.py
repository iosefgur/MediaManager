# ruff: noqa: E501
"""Job handlers of backend/sync: scan_library, extract_metadata, derive_tags, move_files, undo_file_batch."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from sqlalchemy import text

from backend.core.jobs import Handler, JobContext, JobError

from . import events, video
from .library import PathOutsideLibrary, SourceInfo, open_file
from .metadata import (
    read_metadata,
    store_metadata,
    store_path_dates,
    store_unreadable_video,
    store_video_metadata,
)
from .moves import MoveRefused, MoveRequest, move_files
from .scanner import ScanBusy, Scanner, SourceNotNamed, SourceNotScannable
from .tags import derive_tags
from .undo import UndoRefused, undo_batch

log = logging.getLogger("mm.sync.jobs")


async def _wait_for_scan_lock(ctx: JobContext, scanner: Scanner, **kw) -> None:
    """Between the scans of one job another handler may take the scan lock; wait for it (up to
    10 minutes) rather than starting the job over, which would scan the first sources again."""
    for _ in range(120):
        try:
            await scanner.start(**kw)
            return
        except ScanBusy:
            await ctx.heartbeat(None)
            await asyncio.sleep(5)
    raise JobError("scan_busy", "another scan is running", retry=True)


async def scan_library(ctx: JobContext) -> None:
    """Scans, one source at a time, each with its own `scan_runs` row.

    Payload (all optional): `scan_run_id` (the row made by the API, which names its source; if it is
    no longer running the job skips it), `source_ids` (sources to scan after it, in order, each with a
    new row; removed ones are skipped), `source_id` with `folder_path` (a folder of that source, from
    the watcher), `allow_mass_missing`. A job with none of these scans every source in use. A scan
    that is already `running` (left by a crash) is resumed first, whatever the payload says. A source
    that cannot be read fails its own row and the job goes on with the next.
    """
    payload = ctx.payload or {}
    run_id = payload.get("scan_run_id")
    folder_path = payload.get("folder_path")
    allow = bool(payload.get("allow_mass_missing", False))
    try:
        source_ids = [int(x) for x in payload.get("source_ids") or []]
        watcher_source = int(payload["source_id"]) if payload.get("source_id") is not None else None
    except (TypeError, ValueError):
        raise JobError("bad_job", "malformed scan payload", retry=False) from None

    first_stale = False
    started_by: int | None = None
    if run_id is not None:
        async with ctx.engine.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT status, started_by, allow_mass_missing FROM scan_runs WHERE id = :i"),
                    {"i": run_id},
                )
            ).first()
        first_stale = row is None or row.status != "running"  # an old job that ran again: nothing to resume
        if row is not None:  # the rows made for the other sources are the same request
            started_by = row.started_by
            allow = allow or bool(row.allow_mass_missing)

    # (source to scan or None, folder or None, resume the running row only)
    steps: list[tuple[int | None, str | None, bool]] = []
    if watcher_source is not None:
        steps.append((watcher_source, folder_path, False))
    elif run_id is not None:
        if not first_stale:
            steps.append((None, None, True))
    elif folder_path:
        steps.append((None, folder_path, False))  # single-source form from before sources
    for sid in source_ids:
        steps.append((sid, None, False))
    if not steps and run_id is None and watcher_source is None:
        async with ctx.engine.connect() as conn:
            every = await conn.execute(
                text("SELECT id FROM sources WHERE removed_at IS NULL AND path IS NOT NULL ORDER BY id")
            )
            steps = [(sid, None, False) for sid in every.scalars()]

    queue = list(steps)
    done: set[int] = set()  # sources whose whole scan was finished by this job
    first = True
    while queue:
        sid, fpath, resume_only = queue.pop(0)
        if sid is not None and fpath is None and sid in done:
            continue
        scanner = Scanner(ctx.engine, ctx.settings, heartbeat=ctx.heartbeat)
        kw = {
            "source_id": sid,
            "folder_path": fpath,
            "allow_mass_missing": allow,
            "started_by": started_by,
            "resume_only": resume_only,
        }
        try:
            if first:
                await scanner.start(**kw)
            else:
                await _wait_for_scan_lock(ctx, scanner, **kw)
        except ScanBusy:
            raise JobError("scan_busy", "another scan is running", retry=True) from None
        except (SourceNotScannable, SourceNotNamed):
            first = False
            continue  # removed since the job was queued, or not named: nothing to scan
        first = False
        try:
            if scanner.noop:
                continue
            # A run that was already running is resumed whatever was asked for; then ask again.
            if scanner.resumed and sid is not None and (
                scanner.source_id != sid or scanner.scope != (fpath or "")
            ):
                queue.insert(0, (sid, fpath, resume_only))
            await scanner.walk()
            last = not queue
            if last:
                async with ctx.finish() as conn:
                    summary = await scanner.finalize(conn)
            else:
                async with ctx.engine.begin() as conn:
                    summary = await scanner.finalize(conn)
            if not scanner.scope:
                done.add(scanner.source_id)
            log.info(
                "scan %s of source %s %s seen=%s added=%s changed=%s moved=%s missing=%s failed=%s",
                summary.run_id,
                summary.source_id,
                summary.status,
                summary.files_seen,
                summary.files_added,
                summary.files_changed,
                summary.files_moved,
                summary.files_missing,
                summary.files_failed,
            )
        finally:
            await scanner.close()
    if not ctx.finished:
        async with ctx.finish():
            pass


def _read(settings, source, relative_path: str, root: str = "library"):
    with open_file(settings, source, root, relative_path) as f:
        return read_metadata(f, relative_path, now=datetime.now())


async def _keep_path_dates(ctx: JobContext, paths: list[str]) -> None:
    """The folder and file-name dates need no file contents: keep them when the file cannot be read.
    Never hides the error the caller is about to raise."""
    try:
        async with ctx.engine.begin() as conn:
            if await store_path_dates(conn, ctx.asset_id, paths, datetime.now()):
                await conn.execute(
                    text("SELECT enqueue_job('derive_tags', :k, CAST(:a AS bigint))"),
                    {"k": f"asset:{ctx.asset_id}", "a": ctx.asset_id},
                )
                await events.notify_assets(conn, [ctx.asset_id], ["date"])
    except Exception:
        log.exception("asset %s: storing the dates from the path failed", ctx.asset_id)


async def extract_metadata(ctx: JobContext) -> None:
    if ctx.asset_id is None:
        raise JobError("bad_job", "extract_metadata needs an asset", retry=False)
    async with ctx.engine.connect() as conn:
        found = (
            (
                await conn.execute(
                    text(
                        """SELECT af.relative_path, af.root, s.id, s.name, s.path, s.scope, s.first_year,
                                  s.output_dir, s.removed_at
                           FROM asset_files af JOIN folders f ON f.id = af.folder_id
                                JOIN sources s ON s.id = af.source_id
                           WHERE af.asset_id = :a AND af.status = 'present'
                           ORDER BY af.root, (s.removed_at IS NOT NULL), f.is_originals, af.id"""
                    ),
                    {"a": ctx.asset_id},
                )
            )
            .mappings()
            .all()
        )
        asset_type = (
            await conn.execute(text("SELECT asset_type FROM assets WHERE id = :a"), {"a": ctx.asset_id})
        ).scalar()
    paths = [(r["relative_path"], r["root"], SourceInfo.of(r)) for r in found]
    if not paths:
        raise JobError("file_missing", f"asset {ctx.asset_id} has no present file", retry=False)
    if asset_type == "video":
        await _extract_video_metadata(ctx, paths)
        return
    md = None
    last: Exception | None = None
    for path, root, source in paths:  # library copies first, sources in use first
        try:
            md = await asyncio.to_thread(_read, ctx.settings, source, path, root)
            break
        except OSError as e:  # includes FileNotFoundError, PermissionError; try another copy
            last = e
    if md is None:
        # No copy can be read (NAS share unreachable, ...). The folder and file-name dates need no file
        # contents, so keep them now; the error stays retryable so a later read adds EXIF and the rest.
        await _keep_path_dates(ctx, [p for p, _, _ in paths])
        raise JobError("unreadable", f"asset {ctx.asset_id}: {type(last).__name__}", retry=True)
    async with ctx.finish() as conn:
        await store_metadata(conn, ctx.asset_id, md)
        await conn.execute(
            text("SELECT enqueue_job('derive_tags', :k, CAST(:a AS bigint))"),
            {"k": f"asset:{ctx.asset_id}", "a": ctx.asset_id},
        )
        await events.notify_assets(conn, [ctx.asset_id], ["metadata", "date", "location"])


async def _extract_video_metadata(ctx: JobContext, paths: list) -> None:
    """ffprobe, `docs/architecture.md` "Videos", "Metadata". The outcomes:

    - read: store the columns and the `video_tags` / `video_gps` claims, as for a photo's EXIF;
    - ffprobe finds no video: `corrupt_video` (while no poster exists), the dates from the names, done;
    - ffprobe cannot be started: the dates from the names, `video_tools_missing`, no retry (the
      server's start-up check queues the job again once the tools work);
    - no copy can be opened, or ffprobe times out: the dates from the names, a retried I/O error.
    """
    names = [p for p, _, _ in paths]
    md = None
    unreadable = False
    last: Exception | None = None
    for path, root, source in paths:  # library copies first, sources in use first
        try:
            md = await asyncio.to_thread(video.read_video, ctx.settings, source, root, path)
            break
        except video.VideoToolMissing:
            await _keep_path_dates(ctx, names)
            raise JobError("video_tools_missing", "ffprobe could not be started", retry=False) from None
        except video.VideoUnreadable:
            unreadable = True
            break  # the other copies have the same content
        except (OSError, PathOutsideLibrary, video.VideoProbeTimeout) as e:
            last = e  # try another copy
    if md is None and not unreadable:
        await _keep_path_dates(ctx, names)
        raise JobError("unreadable", f"asset {ctx.asset_id}: {type(last).__name__}", retry=True)
    async with ctx.finish() as conn:
        if unreadable:
            await store_unreadable_video(conn, ctx.asset_id, names, datetime.now())
        else:
            await store_video_metadata(conn, ctx.asset_id, md)
        await conn.execute(
            text("SELECT enqueue_job('derive_tags', :k, CAST(:a AS bigint))"),
            {"k": f"asset:{ctx.asset_id}", "a": ctx.asset_id},
        )
        await events.notify_assets(conn, [ctx.asset_id], ["metadata", "date", "location"])


async def derive_tags_job(ctx: JobContext) -> None:
    if ctx.asset_id is None:
        raise JobError("bad_job", "derive_tags needs an asset", retry=False)
    async with ctx.finish() as conn:
        if await derive_tags(conn, ctx.asset_id):
            await events.notify_assets(conn, [ctx.asset_id], ["tags"])


async def move_files_job(ctx: JobContext) -> None:
    """Payload: {"moves": [{"file_id", "revision", "folder_id", "new_name"?}]}; requester is jobs.created_by."""
    async with ctx.engine.connect() as conn:
        requested_by = (
            await conn.execute(text("SELECT created_by FROM jobs WHERE id = :i"), {"i": ctx.job_id})
        ).scalar()
    if requested_by is None:
        raise JobError("bad_job", "move_files needs jobs.created_by", retry=False)
    try:
        moves = [
            MoveRequest(int(m["file_id"]), int(m["revision"]), int(m["folder_id"]), m.get("new_name"))
            for m in ctx.payload["moves"]
        ]
    except (KeyError, TypeError, ValueError):
        raise JobError("bad_job", "malformed moves", retry=False) from None
    try:
        await move_files(
            ctx.engine,
            ctx.settings,
            moves,
            requested_by=requested_by,
            job_id=ctx.job_id,
            heartbeat=ctx.heartbeat,
        )
    except MoveRefused as e:
        raise JobError(e.code, "file operations are switched off", retry=False) from None
    async with ctx.finish():
        pass


async def undo_file_batch_job(ctx: JobContext) -> None:
    """Payload: {"batch_id": n}, the undo batch made by `undoFileBatch` (its `undoes_id` is the batch
    being undone). The requester is the batch's `requested_by`. Each operation succeeds or fails on
    its own; the job ends `done` once every one was tried, and fails only if it cannot run."""
    try:
        batch_id = int(ctx.payload["batch_id"])
    except (KeyError, TypeError, ValueError):
        raise JobError("bad_job", "undo_file_batch needs a batch_id", retry=False) from None
    try:
        await undo_batch(ctx.engine, ctx.settings, batch_id, heartbeat=ctx.heartbeat)
    except MoveRefused as e:
        raise JobError(e.code, "file operations are switched off", retry=False) from None
    except UndoRefused as e:
        raise JobError("bad_job", f"batch {batch_id}: {e.code}", retry=False) from None
    # Photos send their own events, and a folder made or removed sends `resync`.
    async with ctx.finish():
        pass


HANDLERS: dict[str, Handler] = {
    "scan_library": scan_library,
    "extract_metadata": extract_metadata,
    "derive_tags": derive_tags_job,
    "move_files": move_files_job,
    "undo_file_batch": undo_file_batch_job,
}
