"""Job handlers of backend/core: `make_previews`."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from sqlalchemy import text

from backend.core.events import publish
from backend.core.jobs import Handler, JobContext, JobError, enqueue
from backend.core.previews import PreviewError, render_previews
from backend.core.sources import open_original
from backend.core.visibility import visible_file

AI_JOBS = ("detect_faces", "embed_image", "describe_image")  # architecture.md: after previews
READ_ERRORS = ("corrupt_image", "image_too_large")  # set assets.read_error; never retried
_render_slot = asyncio.Semaphore(1)  # one decode at a time: memory and CPU of the NAS


def _render(ctx: JobContext, loc, content_hash: bytes) -> tuple[int, int]:
    s = ctx.settings
    with open_original(s, loc.source_path, loc.output_dir, loc.root, loc.relative_path) as f:
        return render_previews(
            f, s.data_dir, content_hash, s.preview_max_pixels, s.preview_max_pixels_fallback
        )


def _roots_reachable(settings, loc) -> bool:
    """False when the source folder (or the output folder of a local file) cannot be listed."""
    roots = [Path(loc.source_path)] if loc.root == "library" and loc.source_path else []
    out = getattr(settings, "output_root", None)
    if loc.root == "local" and out:
        roots.append(Path(out))
    if not roots:
        return False
    for root in roots:
        try:
            with os.scandir(root) as it:
                next(it, None)
        except OSError:
            return False
    return True


async def make_previews(ctx: JobContext) -> None:
    async with ctx.engine.connect() as conn:
        asset = (
            await conn.execute(
                text("SELECT content_hash FROM assets WHERE id = :id"), {"id": ctx.asset_id}
            )
        ).first()
        paths = (
            await conn.execute(
                text(
                    "SELECT f.relative_path, f.root, s.path AS source_path, s.output_dir"
                    " FROM asset_files f JOIN sources s ON s.id = f.source_id"
                    " WHERE f.asset_id = :id AND f.status = 'present' ORDER BY f.id"
                ),
                {"id": ctx.asset_id},
            )
        ).all()
    if asset is None:
        raise JobError("not_found", f"asset {ctx.asset_id} does not exist", retry=False)
    if not paths:
        raise JobError("file_missing", f"asset {ctx.asset_id} has no file", retry=False)

    size: tuple[int, int] | None = None
    failure = JobError("file_missing", f"asset {ctx.asset_id}: no copy could be read", retry=False)
    for loc in paths:  # copies are identical, so the next one only helps with read problems
        try:
            async with _render_slot:
                size = await asyncio.to_thread(_render, ctx, loc, bytes(asset.content_hash))
            break
        except PreviewError as exc:
            failure = JobError(exc.code, f"asset {ctx.asset_id}", retry=exc.retry)
            if not exc.retry:
                break
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            failure = JobError("io_error", f"asset {ctx.asset_id}: read failed", retry=True)
        except ValueError:  # the path left the library root
            failure = JobError("path_rejected", f"asset {ctx.asset_id}", retry=False)
            break
    share_down = size is None and failure.code == "file_missing"
    if share_down and not all(_roots_reachable(ctx.settings, loc) for loc in paths):
        # The share is down, not the file: try again later (normal retry delay, and `requeue`).
        failure = JobError("library_unavailable", f"asset {ctx.asset_id}: library not reachable", retry=True)
    if size is None:
        if failure.code in READ_ERRORS:  # the photo cannot be shown; clients stop waiting for it
            async with ctx.engine.begin() as conn:
                changed = await conn.execute(
                    text(
                        "UPDATE assets SET read_error = :c WHERE id = :id"
                        " AND read_error IS DISTINCT FROM :c RETURNING id"
                    ),
                    {"c": failure.code, "id": ctx.asset_id},
                )
                if changed.first():
                    await publish(
                        conn, "asset.changed", {"asset_ids": [ctx.asset_id], "aspects": ["previews"]}
                    )
        raise failure

    async with ctx.finish() as conn:
        await conn.execute(
            text(
                "UPDATE assets SET previews_at = now(), read_error = NULL,"
                " width = coalesce(width, :w), height = coalesce(height, :h) WHERE id = :id"
            ),
            {"id": ctx.asset_id, "w": size[0], "h": size[1]},
        )
        await publish(conn, "asset.changed", {"asset_ids": [ctx.asset_id], "aspects": ["previews"]})
        # A hidden original (every file in an [Originals] folder) gets no AI job: it is a near
        # copy of its edited photo and would double faces, people counts and questions.
        hidden = (
            await conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM asset_files WHERE asset_id = :id)"  # noqa: S608 - fixed fragments
                    " AND NOT EXISTS (SELECT 1 FROM asset_files vf WHERE vf.asset_id = :id"
                    f" AND {visible_file('vf')})"
                ),
                {"id": ctx.asset_id},
            )
        ).scalar_one()
        if ctx.settings.enqueue_ai_jobs and not hidden:
            for job_type in AI_JOBS:
                await enqueue(conn, job_type, f"asset:{ctx.asset_id}", ctx.asset_id)


HANDLERS: dict[str, Handler] = {"make_previews": make_previews}
