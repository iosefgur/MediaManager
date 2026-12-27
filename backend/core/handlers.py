"""Job handlers of backend/core: `make_previews`, `make_playback`, `borrow_from_photos`."""

from __future__ import annotations

import asyncio
import os
import shutil
import time
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.core import playback
from backend.core.events import MAX_LISTED_ASSETS, publish
from backend.core.jobs import Handler, JobContext, JobError, enqueue
from backend.core.previews import PreviewError, render_poster, render_previews
from backend.core.sources import open_original, original_path
from backend.core.video import (
    NoFrame,
    VideoTimeout,
    VideoToolMissing,
    poster_png,
    poster_time,
    tool_path,
)
from backend.core.visibility import visible_file

AI_JOBS = ("detect_faces", "embed_image", "describe_image")  # architecture.md: after previews
READ_ERRORS = ("corrupt_image", "image_too_large", "corrupt_video")  # set assets.read_error; never retried
_render_slot = asyncio.Semaphore(1)  # one decode at a time: memory and CPU of the NAS
_playback_slot = asyncio.Semaphore(1)  # one conversion at a time (the runner has one lane for it)


async def queue_playback_if_new(conn: AsyncConnection, asset_id: int) -> None:
    """A video without a playback copy and without a failure gets `make_playback`; reprocessing
    posters never makes copies again (docs/architecture.md, "Playback copies")."""
    new = (
        await conn.execute(
            text(
                "SELECT 1 FROM assets WHERE id = :id AND asset_type = 'video'"
                " AND playback_at IS NULL AND playback_error IS NULL"
            ),
            {"id": asset_id},
        )
    ).first()
    if new:
        await enqueue(conn, "make_playback", f"asset:{asset_id}", asset_id)


def _render(ctx: JobContext, loc, content_hash: bytes) -> tuple[int, int]:
    s = ctx.settings
    with open_original(s, loc.source_path, loc.output_dir, loc.root, loc.relative_path) as f:
        return render_previews(
            f, s.data_dir, content_hash, s.preview_max_pixels, s.preview_max_pixels_fallback
        )


def _render_video(ctx: JobContext, loc, content_hash: bytes, duration_ms: int | None) -> None:
    """The poster frame at 1.0 s (the first frame of a short clip), else the first frame, as the
    two previews. A video that is only unreadable right now is a retry, never `corrupt_video`."""
    s = ctx.settings
    path = original_path(s, loc.source_path, loc.output_dir, loc.root, loc.relative_path)
    first = poster_time(duration_ms)
    png = None
    try:
        for at in (first, 0.0) if first else (0.0,):
            try:
                png = poster_png(s, path, at)
                break
            except NoFrame:
                continue
    except VideoToolMissing:
        raise PreviewError("video_tools_missing") from None
    except VideoTimeout:
        raise PreviewError("io_error", retry=True) from None
    if png is None:
        with open_original(s, loc.source_path, loc.output_dir, loc.root, loc.relative_path) as f:
            f.read(1)  # an OSError here (the share dropped) is a retry, not a damaged video
        raise PreviewError("corrupt_video")
    render_poster(png, s.data_dir, content_hash)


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
                text("SELECT content_hash, asset_type, duration_ms FROM assets WHERE id = :id"),
                {"id": ctx.asset_id},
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

    is_video = asset.asset_type == "video"
    size: tuple[int, int] | None = None
    done = False
    failure = JobError("file_missing", f"asset {ctx.asset_id}: no copy could be read", retry=False)
    for loc in paths:  # copies are identical, so the next one only helps with read problems
        try:
            async with _render_slot:
                if is_video:
                    await asyncio.to_thread(
                        _render_video, ctx, loc, bytes(asset.content_hash), asset.duration_ms
                    )
                    done = True
                else:
                    size = await asyncio.to_thread(_render, ctx, loc, bytes(asset.content_hash))
                    done = True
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
    share_down = not done and failure.code == "file_missing"
    if share_down and not all(_roots_reachable(ctx.settings, loc) for loc in paths):
        # The share is down, not the file: try again later (normal retry delay, and `requeue`).
        failure = JobError("library_unavailable", f"asset {ctx.asset_id}: library not reachable", retry=True)
    if not done:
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
                if is_video and failure.code == "corrupt_video":
                    await queue_playback_if_new(conn, ctx.asset_id)
        raise failure

    async with ctx.finish() as conn:
        if is_video:  # the size and turn come from ffprobe, not from the frame (at most 1600 px)
            await conn.execute(
                text("UPDATE assets SET previews_at = now(), read_error = NULL WHERE id = :id"),
                {"id": ctx.asset_id},
            )
        else:
            await conn.execute(
                text(
                    "UPDATE assets SET previews_at = now(), read_error = NULL,"
                    " width = coalesce(width, :w), height = coalesce(height, :h) WHERE id = :id"
                ),
                {"id": ctx.asset_id, "w": size[0], "h": size[1]},
            )
        await publish(conn, "asset.changed", {"asset_ids": [ctx.asset_id], "aspects": ["previews"]})
        if is_video:
            await queue_playback_if_new(conn, ctx.asset_id)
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
        if ctx.settings.enqueue_ai_jobs and not hidden and not is_video:  # videos get no AI
            for job_type in AI_JOBS:
                await enqueue(conn, job_type, f"asset:{ctx.asset_id}", ctx.asset_id)


# ---- make_playback (docs/architecture.md, "Playback copies")

PLAYBACK_BEAT_SECONDS = 30.0  # heartbeat with progress while ffmpeg runs
PLAYBACK_POLL_SECONDS = 0.5


async def _playback_failed(ctx: JobContext, code: str) -> JobError:
    """Store that this video cannot be converted (so `AssetSummary.playback` is `failed`)."""
    async with ctx.engine.begin() as conn:
        changed = await conn.execute(
            text(
                "UPDATE assets SET playback_at = NULL, playback_error = :c WHERE id = :id"
                " AND asset_type = 'video' AND playback_error IS DISTINCT FROM :c RETURNING id"
            ),
            {"c": code, "id": ctx.asset_id},
        )
        if changed.first():
            await publish(conn, "asset.changed", {"asset_ids": [ctx.asset_id], "aspects": ["playback"]})
    return JobError(code, f"asset {ctx.asset_id}", retry=False)


def _source_readable(ctx: JobContext, loc) -> bool:
    try:
        with open_original(
            ctx.settings, loc.source_path, loc.output_dir, loc.root, loc.relative_path
        ) as f:
            f.read(1)
        return True
    except (OSError, ValueError):
        return False


def _first_readable(ctx: JobContext, paths) -> tuple[object, Path] | JobError:
    """The first present copy that can be opened, with its path; or the error to raise."""
    failure = JobError("file_missing", f"asset {ctx.asset_id}: no copy could be read", retry=False)
    for loc in paths:
        try:
            return loc, original_path(
                ctx.settings, loc.source_path, loc.output_dir, loc.root, loc.relative_path
            )
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            failure = JobError("io_error", f"asset {ctx.asset_id}: read failed", retry=True)
        except ValueError:  # the path left the library root
            return JobError("path_rejected", f"asset {ctx.asset_id}", retry=False)
    if failure.code == "file_missing" and not all(_roots_reachable(ctx.settings, loc) for loc in paths):
        return JobError("library_unavailable", f"asset {ctx.asset_id}: library not reachable", retry=True)
    return failure


async def make_playback(ctx: JobContext) -> None:
    async with ctx.engine.connect() as conn:
        asset = (
            await conn.execute(
                text("SELECT content_hash, asset_type, duration_ms FROM assets WHERE id = :id"),
                {"id": ctx.asset_id},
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
    if asset.asset_type != "video":
        raise JobError("not_a_video", f"asset {ctx.asset_id} is not a video", retry=False)
    if not paths:
        raise JobError("file_missing", f"asset {ctx.asset_id} has no file", retry=False)
    s = ctx.settings
    if tool_path(s, "ffmpeg") is None or tool_path(s, "ffprobe") is None:
        raise JobError("video_tools_missing", "ffmpeg or ffprobe is not available", retry=False)

    found = await asyncio.to_thread(_first_readable, ctx, paths)
    if isinstance(found, JobError):
        raise found
    loc, src = found
    try:
        field_order, probed = await asyncio.to_thread(playback.probe, s, src)
    except VideoToolMissing:
        raise JobError("video_tools_missing", "ffmpeg or ffprobe is not available", retry=False) from None
    except VideoTimeout:
        raise JobError("io_error", f"asset {ctx.asset_id}: probe timed out", retry=True) from None
    except playback.NoVideoStream:
        if not await asyncio.to_thread(_source_readable, ctx, loc):
            raise JobError("io_error", f"asset {ctx.asset_id}: read failed", retry=True) from None
        raise await _playback_failed(ctx, "cannot_convert") from None
    duration = asset.duration_ms / 1000 if asset.duration_ms else probed
    limit = playback.time_limit(duration)

    dest = playback.playback_path(s.data_dir, bytes(asset.content_hash))
    tmp = playback.temp_path(dest, ctx.job_id)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(dest.parent).free < playback.MIN_FREE_BYTES:
            raise OSError("the data disk is full")
    except OSError:
        raise JobError("io_error", "the data folder is full or cannot be written", retry=True) from None

    verdict = "ok"
    async with _playback_slot:
        conv = None
        try:
            conv = playback.Conversion(s, src, tmp, field_order)
            last_beat = time.monotonic()
            while conv.running():
                await asyncio.sleep(PLAYBACK_POLL_SECONDS)
                if conv.elapsed > limit:
                    verdict = "timed_out"
                    break
                if time.monotonic() - last_beat >= PLAYBACK_BEAT_SECONDS:
                    last_beat = time.monotonic()
                    await ctx.heartbeat({"done": round(conv.seconds, 1), "total": round(duration or 0, 1)})
            if conv is not None:
                await asyncio.to_thread(conv.kill)  # also joins an ended process
                if verdict == "ok" and (conv.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0):
                    verdict = "failed"
            if verdict == "ok":
                await asyncio.to_thread(playback.flush_file, tmp)
                os.replace(tmp, dest)
        except VideoToolMissing:
            raise JobError("video_tools_missing", "ffmpeg is not available", retry=False) from None
        except OSError:
            raise JobError("io_error", f"asset {ctx.asset_id}: write failed", retry=True) from None
        finally:  # a lost lease, a shutdown or a failure: ffmpeg stops and no half copy stays
            if conv is not None:
                conv.kill()
            tmp.unlink(missing_ok=True)

    if verdict == "timed_out":
        raise await _playback_failed(ctx, "timed_out")
    if verdict == "failed":
        if not await asyncio.to_thread(_source_readable, ctx, loc):  # the share dropped meanwhile
            raise JobError("io_error", f"asset {ctx.asset_id}: read failed", retry=True)
        raise await _playback_failed(ctx, "cannot_convert")
    async with ctx.finish() as conn:
        await conn.execute(
            text(
                "UPDATE assets SET playback_at = now(), playback_error = NULL"
                " WHERE id = :id AND asset_type = 'video'"
            ),
            {"id": ctx.asset_id},
        )
        await publish(conn, "asset.changed", {"asset_ids": [ctx.asset_id], "aspects": ["playback"]})


# ---- borrow_from_photos (docs/architecture.md, "People in videos")


async def publish_borrowed(conn: AsyncConnection, rows) -> None:
    """Events of one run of `borrow_from_photos()` (docs/events.md): `asset.changed` for each video
    whose guesses (`people`) or borrowed place (`location`) changed, one event per set of aspects
    (a video with both is in the one with both); `person.changed` for each person in the rows. More
    than 200 videos: one `resync` with `bulk_change` instead of the asset events."""
    aspects: dict[int, set[str]] = {}
    persons: set[int] = set()
    for r in rows:
        aspects.setdefault(r.asset_id, set()).add("people" if r.aspect == "people" else "location")
        if r.person_id is not None:
            persons.add(r.person_id)
    if len(aspects) > MAX_LISTED_ASSETS:
        await publish(conn, "resync", {"reason": "bulk_change"})
    else:
        by_kind: dict[tuple[str, ...], list[int]] = {}
        for asset_id in sorted(aspects):
            by_kind.setdefault(tuple(sorted(aspects[asset_id], reverse=True)), []).append(asset_id)
        for kind, ids in by_kind.items():
            await publish(conn, "asset.changed", {"asset_ids": ids, "aspects": list(kind)})
    for person_id in sorted(persons):
        await publish(conn, "person.changed", {"person_id": person_id, "merged_into_id": None})


async def borrow_from_photos(ctx: JobContext) -> None:
    """`asset:<video>` (`asset_id` set) or `library` (every video). Pure SQL: the rule of migration
    0020 runs in the transaction that finishes the job, which is locked last (`finish_last`): the rule
    and `bulkSetVideoPeople` lock the rows first and the job row after, as the undo does."""
    videos = None if ctx.asset_id is None else [ctx.asset_id]
    async with ctx.finish_last() as conn:
        rows = (
            await conn.execute(
                text("SELECT asset_id, person_id, aspect FROM borrow_from_photos(CAST(:v AS bigint[]))"),
                {"v": videos},
            )
        ).all()
        await publish_borrowed(conn, rows)


HANDLERS: dict[str, Handler] = {
    "make_previews": make_previews,
    "make_playback": make_playback,
    "borrow_from_photos": borrow_from_photos,
}
