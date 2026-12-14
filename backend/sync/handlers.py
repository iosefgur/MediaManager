# ruff: noqa: E501
"""Job handlers of backend/sync: scan_library, extract_metadata, derive_tags, move_files, undo_file_batch."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from sqlalchemy import text

from backend.core.jobs import Handler, JobContext, JobError

from . import events
from .library import open_readonly, settings_for_root
from .metadata import read_metadata, store_metadata, store_path_dates
from .moves import MoveRefused, MoveRequest, move_files
from .scanner import ScanBusy, Scanner
from .tags import derive_tags
from .undo import UndoRefused, undo_batch

log = logging.getLogger("mm.sync.jobs")


async def scan_library(ctx: JobContext) -> None:
    """Payload (all optional): scan_run_id (made by the API), folder_path (watcher), allow_mass_missing."""
    payload = ctx.payload or {}
    run_id = payload.get("scan_run_id")
    if run_id is not None:
        async with ctx.engine.connect() as conn:
            status = (
                await conn.execute(text("SELECT status FROM scan_runs WHERE id = :i"), {"i": run_id})
            ).scalar()
        if status != "running":  # an old job that ran again: nothing to do
            async with ctx.finish():
                return
    scanner = Scanner(ctx.engine, ctx.settings, heartbeat=ctx.heartbeat)
    try:
        await scanner.start(
            folder_path=payload.get("folder_path"),
            allow_mass_missing=bool(payload.get("allow_mass_missing", False)),
        )
    except ScanBusy:
        raise JobError("scan_busy", "another scan is running", retry=True) from None
    try:
        if scanner.noop:
            async with ctx.finish():
                return
        await scanner.walk()
        async with ctx.finish() as conn:
            summary = await scanner.finalize(conn)
        log.info(
            "scan %s %s seen=%s added=%s changed=%s moved=%s missing=%s failed=%s",
            summary.run_id,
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


def _read(settings, relative_path: str, root: str = "library"):
    with open_readonly(settings_for_root(settings, root), relative_path) as f:
        return read_metadata(f, relative_path, now=datetime.now())


async def extract_metadata(ctx: JobContext) -> None:
    if ctx.asset_id is None:
        raise JobError("bad_job", "extract_metadata needs an asset", retry=False)
    async with ctx.engine.connect() as conn:
        paths = (
            (
                await conn.execute(
                    text(
                        """SELECT af.relative_path, af.root FROM asset_files af JOIN folders f ON f.id = af.folder_id
                       WHERE af.asset_id = :a AND af.status = 'present'
                       ORDER BY af.root, f.is_originals, af.id"""
                    ),
                    {"a": ctx.asset_id},
                )
            )
            .all()
        )
    if not paths:
        raise JobError("file_missing", f"asset {ctx.asset_id} has no present file", retry=False)
    md = None
    last: Exception | None = None
    for path, root in paths:  # library copies first
        try:
            md = await asyncio.to_thread(_read, ctx.settings, path, root)
            break
        except OSError as e:  # includes FileNotFoundError, PermissionError; try another copy
            last = e
    if md is None:
        # No copy can be read (NAS share unreachable, ...). The folder and file-name dates need no file
        # contents, so keep them now; the error stays retryable so a later read adds EXIF and the rest.
        try:
            async with ctx.engine.begin() as conn:
                if await store_path_dates(conn, ctx.asset_id, [p for p, _ in paths], datetime.now()):
                    await conn.execute(
                        text("SELECT enqueue_job('derive_tags', :k, CAST(:a AS bigint))"),
                        {"k": f"asset:{ctx.asset_id}", "a": ctx.asset_id},
                    )
                    await events.notify_assets(conn, [ctx.asset_id], ["date"])
        except Exception:  # never hide the real error below
            log.exception("asset %s: storing the dates from the path failed", ctx.asset_id)
        raise JobError("unreadable", f"asset {ctx.asset_id}: {type(last).__name__}", retry=True)
    async with ctx.finish() as conn:
        await store_metadata(conn, ctx.asset_id, md)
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
