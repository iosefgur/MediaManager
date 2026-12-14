"""Job handlers of backend/core: `make_previews`."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from sqlalchemy import text

from backend.core.events import publish
from backend.core.jobs import Handler, JobContext, JobError, enqueue
from backend.core.previews import PreviewError, render_previews

AI_JOBS = ("detect_faces", "embed_image", "describe_image")  # architecture.md: after previews
READ_ERRORS = ("corrupt_image", "image_too_large")  # set assets.read_error; never retried
_render_slot = asyncio.Semaphore(1)  # one decode at a time: memory and CPU of the NAS


def _render(ctx: JobContext, relative_path: str, content_hash: bytes) -> tuple[int, int]:
    from backend.sync.library import open_readonly  # reading goes through one module

    s = ctx.settings
    with open_readonly(s, relative_path) as f:
        return render_previews(
            f, s.data_dir, content_hash, s.preview_max_pixels, s.preview_max_pixels_fallback
        )


def _roots_reachable(settings) -> bool:
    """False when the library root (or a configured local output root) cannot be listed."""
    roots = [settings.library_root]
    out = getattr(settings, "output_root", None)
    if out:
        roots.append(Path(out))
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
                    "SELECT relative_path FROM asset_files"
                    " WHERE asset_id = :id AND status = 'present' ORDER BY id"
                ),
                {"id": ctx.asset_id},
            )
        ).scalars().all()
    if asset is None:
        raise JobError("not_found", f"asset {ctx.asset_id} does not exist", retry=False)
    if not paths:
        raise JobError("file_missing", f"asset {ctx.asset_id} has no file", retry=False)

    size: tuple[int, int] | None = None
    failure = JobError("file_missing", f"asset {ctx.asset_id}: no copy could be read", retry=False)
    for path in paths:  # copies are identical, so the next one only helps with read problems
        try:
            async with _render_slot:
                size = await asyncio.to_thread(_render, ctx, path, bytes(asset.content_hash))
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
    if size is None and failure.code == "file_missing" and not _roots_reachable(ctx.settings):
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
                    "SELECT EXISTS (SELECT 1 FROM asset_files WHERE asset_id = :id)"
                    " AND NOT EXISTS (SELECT 1 FROM asset_files WHERE asset_id = :id AND NOT in_originals)"
                ),
                {"id": ctx.asset_id},
            )
        ).scalar_one()
        if ctx.settings.enqueue_ai_jobs and not hidden:
            for job_type in AI_JOBS:
                await enqueue(conn, job_type, f"asset:{ctx.asset_id}", ctx.asset_id)


HANDLERS: dict[str, Handler] = {"make_previews": make_previews}
