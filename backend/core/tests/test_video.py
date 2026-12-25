"""Videos in backend/core: the tool check, poster frames in `make_previews`, no AI for videos, the
healing queue. Most tests use a fake ffmpeg (a script that records its calls and writes a PNG); the
tests marked `real_ffmpeg` make synthetic clips with the real tools and skip clearly when they are
not installed (docs/architecture.md, "Videos"). Synthetic data only.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import text

from backend.core import handlers as handlers_module
from backend.core.config import Settings
from backend.core.handlers import HANDLERS
from backend.core.jobs import enqueue
from backend.core.previews import preview_path
from backend.core.requeue import requeue_missing, requeue_videos
from backend.core.runner import JobRunner
from backend.core.video import (
    POSTER_AT_SECONDS,
    poster_command,
    poster_time,
    tool_path,
    tools_work,
)

FAKE = textwrap.dedent(
    """
    import io, json, os, sys, time
    here = os.path.dirname(os.path.abspath(__file__))
    args = sys.argv[1:]
    mode_file = os.path.join(here, "mode.txt")
    mode = open(mode_file).read().strip() if os.path.exists(mode_file) else "ok"
    with open(os.path.join(here, "calls.jsonl"), "a") as log:
        log.write(json.dumps(args) + "\\n")
    if args == ["-version"]:
        print("fake tool 1.0")
        sys.exit(1 if mode == "broken" else 0)
    at = args[args.index("-ss") + 1] if "-ss" in args else None
    if mode == "no_frame" or (mode == "no_frame_at_1" and at != "0"):
        sys.exit(1)
    if mode == "slow":
        time.sleep(4)
    if mode == "garbage":
        sys.stdout.buffer.write(b"not a png")
        sys.exit(0)
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (640, 360), "teal").save(out, "PNG")
    sys.stdout.buffer.write(out.getvalue())
    """
)


@pytest.fixture
def fake(tmp_path):
    """A fake ffmpeg/ffprobe: returns (path, set_mode, calls)."""
    folder = tmp_path / "faketool"
    folder.mkdir()
    script = folder / "fake_tool.py"
    script.write_text(FAKE)
    if os.name == "nt":
        exe = folder / "fake_tool.bat"
        exe.write_text(f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n')
    else:
        exe = folder / "fake_tool.sh"
        exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        exe.chmod(0o755)

    def set_mode(mode: str) -> None:
        (folder / "mode.txt").write_text(mode)

    def calls() -> list[list[str]]:
        log = folder / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return exe, set_mode, calls


def with_tools(settings: Settings, exe: Path, **extra) -> Settings:
    return settings.model_copy(update={"ffmpeg": str(exe), "ffprobe": str(exe), **extra})


# ---------------------------------------------------------------- the tools

def test_poster_time_is_one_second_or_the_first_frame():
    assert POSTER_AT_SECONDS == 1.0
    assert [poster_time(x) for x in (None, 500, 1999, 2000, 2001, 60_000)] == [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]


def test_poster_command_is_the_documented_one():
    cmd = poster_command("ffmpeg", Path("/v/x.mp4"), 1.0)
    assert cmd[:8] == ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", "1", "-i"]
    assert cmd[8] == os.fspath(Path("/v/x.mp4"))
    assert cmd[9:15] == ["-map", "0:v:0", "-frames:v", "1", "-an", "-sn"]
    assert cmd[15] == "-vf" and cmd[16] == (
        "scale=iw*sar:ih,setsar=1,scale='min(1600,iw)':'min(1600,ih)':force_original_aspect_ratio=decrease"
    )
    assert cmd[17:] == ["-f", "image2pipe", "-c:v", "png", "-"]
    assert poster_command("ffmpeg", Path("/v/x.mp4"), 0.0)[6] == "0"


def test_tools_work_needs_both_programs(settings, fake, tmp_path):
    exe, mode, calls = fake
    assert tools_work(with_tools(settings, exe)) is True
    assert [c for c in calls() if c == ["-version"]] == [["-version"], ["-version"]]  # each one, once
    mode("broken")
    assert tools_work(with_tools(settings, exe)) is False
    missing = tmp_path / "nowhere" / "ffmpeg.exe"
    broken = settings.model_copy(update={"ffmpeg": str(missing), "ffprobe": str(exe)})
    assert tools_work(broken) is bool(shutil.which("ffmpeg"))  # a real ffmpeg on PATH is the fallback
    mode("ok")
    assert tool_path(settings.model_copy(update={"ffmpeg": str(exe)}), "ffmpeg") == str(exe)


def test_default_settings_name_the_documented_paths():
    s = Settings(database_url="postgresql://x", data_dir=Path("."))
    assert s.ffmpeg == r"D:\MediaManagerData\tools\ffmpeg\bin\ffmpeg.exe"
    assert s.ffprobe == r"D:\MediaManagerData\tools\ffmpeg\bin\ffprobe.exe"
    assert s.video_timezone == ""


async def test_status_reports_the_check(settings, engine, fake):
    from backend.core.status import StatusProvider

    exe, mode, _ = fake
    provider = StatusProvider(engine, with_tools(settings, exe))
    assert provider.video_tools_available is False  # until it is checked
    assert await provider.check_video_tools() is True
    assert (await provider.get())["video_tools_available"] is True
    mode("broken")
    assert await provider.check_video_tools() is False
    assert (await provider.get())["video_tools_available"] is False


# ---------------------------------------------------------------- make_previews for a video

async def make_video(engine, settings, name: str, data: bytes | None = b"fake video bytes", *, duration_ms=5000,
                     previews=False, read_error=None, status="present", in_originals=False):
    folder = settings.library_root / "VideoCore"
    folder.mkdir(parents=True, exist_ok=True)
    if data is not None:
        (folder / name).write_bytes(data)
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        fid = (await conn.execute(text("SELECT id FROM folders WHERE parent_id = :r AND name = 'VideoCore'"),
                                  {"r": root})).scalar_one_or_none()
        if fid is None:
            fid = (await conn.execute(text("INSERT INTO folders (parent_id, parent_path, name)"
                                           " SELECT :r, relative_path, 'VideoCore' FROM folders WHERE id = :r"
                                           " RETURNING id"), {"r": root})).scalar_one()
        if in_originals:
            fid = (await conn.execute(text("INSERT INTO folders (parent_id, parent_path, name)"
                                           " SELECT :p, relative_path, '[Originals]' FROM folders WHERE id = :p"
                                           " ON CONFLICT DO NOTHING RETURNING id"), {"p": fid})).scalar_one()
        h = os.urandom(32)
        aid = (await conn.execute(
            text("INSERT INTO assets (content_hash, byte_size, mime_type, asset_type, orientation, duration_ms,"
                 " previews_at, read_error) VALUES (:h, 10, 'video/mp4', 'video', 1, :d,"
                 " CASE WHEN :p THEN now() END, :e) RETURNING id"),
            {"h": h, "d": duration_ms, "p": previews, "e": read_error})).scalar_one()
        await conn.execute(
            text("INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, status,"
                 " missing_since) SELECT :a, id, relative_path, :n, 10, 1, :s,"
                 " CASE WHEN CAST(:s AS text) = 'missing' THEN now() END FROM folders WHERE id = :f"),
            {"a": aid, "f": fid, "n": name, "s": status})
        job = await enqueue(conn, "make_previews", f"asset:{aid}", aid)
    return aid, h, job


async def run_until_settled(settings, engine, job, wait_for_error=False):
    runner = JobRunner(settings, engine, dict(HANDLERS))
    task = asyncio.create_task(runner.run())
    try:
        async with asyncio.timeout(30):
            while True:
                async with engine.connect() as conn:
                    r = (await conn.execute(text("SELECT status, error_code, attempts FROM jobs WHERE id = :i"),
                                            {"i": job})).one()
                if r.status in ("done", "failed") or (wait_for_error and r.error_code):
                    return r
                await asyncio.sleep(0.1)
    finally:
        runner.stop()
        await task


async def row(engine, sql, **p):
    async with engine.connect() as conn:
        return (await conn.execute(text(sql), p)).one()


async def test_poster_frame_becomes_thumb_and_preview_and_no_ai_jobs(settings, engine, fake):
    exe, _, calls = fake
    s = with_tools(settings, exe, enqueue_ai_jobs=True)
    aid, h, job = await make_video(engine, s, "poster.mp4", duration_ms=5000)
    r = await run_until_settled(s, engine, job)
    assert r.status == "done"
    assert Image.open(preview_path(s.data_dir, h, "preview")).size == (640, 360)  # never enlarged
    assert Image.open(preview_path(s.data_dir, h, "thumb")).size == (320, 180)
    got = await row(engine, "SELECT previews_at, width, height, read_error FROM assets WHERE id = :i", i=aid)
    assert got.previews_at is not None and (got.width, got.height, got.read_error) == (None, None, None)
    async with engine.connect() as conn:
        types = set((await conn.execute(text("SELECT job_type FROM jobs WHERE asset_id = :i"), {"i": aid})).scalars())
    # no AI job, even with AI jobs switched on; the playback copy is queued after the poster
    assert types == {"make_previews", "make_playback"}
    frame_calls = [c for c in calls() if "-ss" in c]
    assert len(frame_calls) == 1 and frame_calls[0][frame_calls[0].index("-ss") + 1] == "1"
    assert frame_calls[0][frame_calls[0].index("-i") + 1].endswith("poster.mp4")


@pytest.mark.parametrize("duration_ms, at", [(1500, "0"), (None, "0"), (2000, "1")])
async def test_poster_second_depends_on_the_duration(settings, engine, fake, duration_ms, at):
    exe, _, calls = fake
    s = with_tools(settings, exe)
    _, _, job = await make_video(engine, s, f"d{duration_ms}.mp4", duration_ms=duration_ms)
    before = len(calls())
    assert (await run_until_settled(s, engine, job)).status == "done"
    frame_calls = [c for c in calls()[before:] if "-ss" in c]
    assert [c[c.index("-ss") + 1] for c in frame_calls] == [at]


async def test_no_frame_at_one_second_tries_the_first_frame_once(settings, engine, fake):
    exe, mode, calls = fake
    mode("no_frame_at_1")
    s = with_tools(settings, exe)
    aid, h, job = await make_video(engine, s, "second_try.mp4")
    before = len(calls())
    assert (await run_until_settled(s, engine, job)).status == "done"
    assert [c[c.index("-ss") + 1] for c in calls()[before:] if "-ss" in c] == ["1", "0"]
    assert preview_path(s.data_dir, h, "thumb").is_file()
    mode("ok")


async def test_no_frame_at_all_is_corrupt_video_without_retry(settings, engine, fake):
    exe, mode, calls = fake
    mode("no_frame")
    s = with_tools(settings, exe)
    aid, h, job = await make_video(engine, s, "broken-name.mp4")
    r = await run_until_settled(s, engine, job)
    assert (r.status, r.error_code, r.attempts) == ("failed", "corrupt_video", 1)
    got = await row(engine, "SELECT read_error, previews_at FROM assets WHERE id = :i", i=aid)
    assert (got.read_error, got.previews_at) == ("corrupt_video", None)
    msg = (await row(engine, "SELECT error_message FROM jobs WHERE id = :i", i=job)).error_message
    assert "broken-name" not in msg
    assert not preview_path(s.data_dir, h, "thumb").exists()
    mode("garbage")  # a picture that is no picture: also corrupt_video
    aid2, _, job2 = await make_video(engine, s, "garbage.mp4")
    r = await run_until_settled(s, engine, job2)
    assert (r.status, r.error_code) == ("failed", "corrupt_video")
    mode("ok")


async def test_a_good_frame_clears_corrupt_video(settings, engine, fake):
    exe, mode, _ = fake
    s = with_tools(settings, exe)
    aid, _, job = await make_video(engine, s, "cleared.mp4", read_error="corrupt_video")
    assert (await run_until_settled(s, engine, job)).status == "done"
    assert (await row(engine, "SELECT read_error FROM assets WHERE id = :i", i=aid)).read_error is None


async def test_missing_ffmpeg_fails_without_retry_and_marks_nothing(settings, engine, tmp_path):
    s = settings.model_copy(update={"ffmpeg": str(tmp_path / "no" / "ffmpeg.exe")})
    if shutil.which("ffmpeg"):
        pytest.skip("an ffmpeg on PATH is used as a fallback")
    aid, _, job = await make_video(engine, s, "tools.mp4")
    r = await run_until_settled(s, engine, job)
    assert (r.status, r.error_code, r.attempts) == ("failed", "video_tools_missing", 1)
    got = await row(engine, "SELECT read_error, previews_at FROM assets WHERE id = :i", i=aid)
    assert (got.read_error, got.previews_at) == (None, None)  # healed by the next start


async def test_time_out_is_retried_and_sets_nothing(settings, engine, fake, monkeypatch):
    exe, mode, _ = fake
    mode("slow")
    s = with_tools(settings, exe)
    monkeypatch.setattr(handlers_module, "poster_png", functools.partial(handlers_module.poster_png, timeout=1.0))
    aid, _, job = await make_video(engine, s, "slow.mp4")
    r = await run_until_settled(s, engine, job, wait_for_error=True)
    assert (r.status, r.error_code) == ("queued", "io_error")
    got = await row(engine, "SELECT read_error, previews_at FROM assets WHERE id = :i", i=aid)
    assert (got.read_error, got.previews_at) == (None, None)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE jobs SET status = 'cancelled', finished_at = now() WHERE id = :i"), {"i": job})
    mode("ok")


async def test_file_gone_from_disk_is_file_missing(settings, engine, fake):
    exe, _, _ = fake
    s = with_tools(settings, exe)
    _, _, job = await make_video(engine, s, "vanished.mp4", data=None)
    r = await run_until_settled(s, engine, job)
    assert (r.status, r.error_code) == ("failed", "file_missing")


async def test_an_original_copy_gets_its_poster_too(settings, engine, fake):
    exe, _, _ = fake
    s = with_tools(settings, exe)
    (s.library_root / "VideoCore" / "[Originals]").mkdir(parents=True, exist_ok=True)
    folder = s.library_root / "VideoCore" / "[Originals]"
    (folder / "orig.mp4").write_bytes(b"fake")
    aid, h, job = await make_video(engine, s, "orig.mp4", data=None, in_originals=True)
    # the file path of the row is VideoCore/[Originals]/orig.mp4, as written above
    assert (await run_until_settled(s, engine, job)).status == "done"
    assert preview_path(s.data_dir, h, "preview").is_file()


# ---------------------------------------------------------------- requeue

async def jobs_of(engine, aid):
    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT job_type, status FROM jobs WHERE asset_id = :a ORDER BY id"), {"a": aid})
        return sorted(rows.all())


async def clear_jobs(engine, *aids):
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE asset_id = ANY(CAST(:a AS bigint[]))"), {"a": list(aids)})


async def test_healing_queues_videos_missing_metadata_or_previews_only(settings, engine):
    new, _, job_new = await make_video(engine, settings, "heal_new.mp4")
    done, _, job_done = await make_video(engine, settings, "heal_done.mp4", previews=True)
    damaged, _, job_damaged = await make_video(engine, settings, "heal_bad.mp4", read_error="corrupt_video")
    live, _, job_live = await make_video(engine, settings, "heal_live.mp4")
    gone, _, job_gone = await make_video(engine, settings, "heal_gone.mp4", status="missing")
    async with engine.begin() as conn:  # the jobs made with the assets would count as live: start clean
        await conn.execute(text("DELETE FROM jobs WHERE id = ANY(CAST(:j AS bigint[]))"),
                           {"j": [job_new, job_done, job_damaged, job_gone]})
        await conn.execute(text("UPDATE assets SET metadata_at = now() WHERE id = :a"), {"a": done})
        await conn.execute(text("UPDATE assets SET metadata_at = now() WHERE id = :a"), {"a": live})
    counts = await requeue_videos(engine, dry_run=True)
    assert counts["extract_metadata"] >= 1 and counts["make_previews"] >= 1
    assert await jobs_of(engine, new) == []  # a dry run writes nothing
    await requeue_videos(engine)
    every = [("extract_metadata", "queued"), ("make_playback", "queued"), ("make_previews", "queued")]
    assert await jobs_of(engine, new) == every
    assert await jobs_of(engine, done) == [("make_playback", "queued")]  # only the copy is missing
    assert await jobs_of(engine, damaged) == [("make_playback", "queued")]  # corrupt_video: no poster or metadata job
    assert await jobs_of(engine, live) == [("make_playback", "queued"), ("make_previews", "queued")]  # live job stays alone
    assert await jobs_of(engine, gone) == []  # its file is missing
    await requeue_videos(engine)  # again: nothing is queued twice
    assert await jobs_of(engine, new) == every
    await clear_jobs(engine, new, done, damaged, live, gone)


async def test_requeue_missing_leaves_videos_alone_without_tools_and_never_gives_them_ai(settings, engine):
    v, _, job = await make_video(engine, settings, "ai_never.mp4", previews=True)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE assets SET metadata_at = now() WHERE id = :a"), {"a": v})
        await conn.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": job})
    counts = await requeue_missing(engine, videos=False)
    assert await jobs_of(engine, v) == []  # no AI job, and no video job without tools
    assert {"detect_faces", "embed_image", "describe_image"} <= set(counts)
    await requeue_missing(engine)  # tools work: still no AI job (the database would refuse one)
    assert await jobs_of(engine, v) == [("make_playback", "queued")]  # only the copy is missing


async def test_the_start_queue_runs_once_the_tools_work(settings, engine, fake):
    from backend.api.app import _queue_videos

    v, _, job = await make_video(engine, settings, "heal_start.mp4")
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": job})
    await _queue_videos(engine)
    assert ("make_previews", "queued") in await jobs_of(engine, v)
    await clear_jobs(engine, v)


# ---------------------------------------------------------------- real tools

def _real_tools() -> bool:
    s = Settings(database_url="postgresql://x", data_dir=Path("."))
    return tools_work(s)


real = pytest.mark.skipif(not _real_tools(), reason="ffmpeg and ffprobe are not installed (MM_FFMPEG, MM_FFPROBE)")


def _make_clip(path: Path, *, seconds=3, size="320x240", extra: list[str] | None = None) -> None:
    s = Settings(database_url="postgresql://x", data_dir=Path("."))
    cmd = [tool_path(s, "ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
           f"testsrc=duration={seconds}:size={size}:rate=10", "-pix_fmt", "yuv420p", "-c:v", "mpeg4",
           *(extra or []), str(path)]
    subprocess.run(cmd, check=True, timeout=60)  # noqa: S603


@real
async def test_real_poster_frame_of_a_synthetic_clip(settings, engine):
    aid, h, job = await make_video(engine, settings, "real.mp4", data=None, duration_ms=3000)
    _make_clip(settings.library_root / "VideoCore" / "real.mp4")
    assert (await run_until_settled(settings, engine, job)).status == "done"
    assert Image.open(preview_path(settings.data_dir, h, "preview")).size == (320, 240)
    assert Image.open(preview_path(settings.data_dir, h, "thumb")).size == (320, 240)


@real
async def test_real_poster_of_a_wide_clip_is_reduced_to_1600(settings, engine):
    aid, h, job = await make_video(engine, settings, "wide.mp4", data=None, duration_ms=3000)
    _make_clip(settings.library_root / "VideoCore" / "wide.mp4", size="2400x1000")
    assert (await run_until_settled(settings, engine, job)).status == "done"
    assert Image.open(preview_path(settings.data_dir, h, "preview")).size == (1600, 667)
    assert Image.open(preview_path(settings.data_dir, h, "thumb")).size == (320, 133)


@real
async def test_real_poster_of_a_clip_with_non_square_pixels_is_displayed_square(settings, engine):
    aid, h, job = await make_video(engine, settings, "sar.mp4", data=None, duration_ms=3000)
    _make_clip(settings.library_root / "VideoCore" / "sar.mp4", size="160x120", extra=["-vf", "setsar=2/1"])
    assert (await run_until_settled(settings, engine, job)).status == "done"
    assert Image.open(preview_path(settings.data_dir, h, "preview")).size == (320, 120)


@real
async def test_real_short_clip_and_unreadable_file(settings, engine):
    aid, h, job = await make_video(engine, settings, "short.mp4", data=None, duration_ms=1000)
    _make_clip(settings.library_root / "VideoCore" / "short.mp4", seconds=1)
    assert (await run_until_settled(settings, engine, job)).status == "done"
    _, _, job = await make_video(engine, settings, "notavideo.mp4", data=b"this is not a video at all")
    r = await run_until_settled(settings, engine, job)
    assert (r.status, r.error_code) == ("failed", "corrupt_video")
