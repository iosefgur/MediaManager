"""Playback copies (`make_playback`, docs/architecture.md, "Playback copies"). The conversion tests
generate small clips in the old formats of the library with the real ffmpeg (synthetic pictures and
tones only) and skip clearly when it is not installed; the others use a fake ffmpeg. The lane, the
queueing rules and the failure rules are checked without a real conversion.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from backend.core import handlers as handlers_module
from backend.core import playback
from backend.core.config import Settings
from backend.core.handlers import HANDLERS
from backend.core.jobs import JobContext, enqueue
from backend.core.playback import playback_path, temp_path, time_limit, video_filter
from backend.core.runner import JobRunner
from backend.core.tests.test_video import (
    _real_tools,
    make_video,
    row,
    run_until_settled,
    with_tools,
)
from backend.core.video import tool_path

real = pytest.mark.skipif(not _real_tools(), reason="ffmpeg and ffprobe are not installed (MM_FFMPEG, MM_FFPROBE)")

# A fake ffmpeg: the mode file in its folder says what it does. "slow" writes a part of the output
# and some progress, then waits; "fail" fails at once; "ok" writes a few bytes (not a real copy).
FAKE = textwrap.dedent(
    """
    import os, sys, time
    here = os.path.dirname(os.path.abspath(__file__))
    mode = open(os.path.join(here, "mode.txt")).read().strip()
    out = sys.argv[-1]
    open(os.path.join(here, "pid.txt"), "w").write(str(os.getpid()))
    if mode == "fail":
        sys.exit(1)
    open(out, "wb").write(b"partial")
    if mode == "slow":
        print("out_time_us=2500000", flush=True)
        time.sleep(30)
        open(os.path.join(here, "finished.txt"), "w").write("yes")
    if mode == "ok":
        print("out_time_us=1000000", flush=True)
    """
)


@pytest.fixture
def fake_ffmpeg(tmp_path):
    folder = tmp_path / "fakeffmpeg"
    folder.mkdir()
    (folder / "fake.py").write_text(FAKE)
    if os.name == "nt":
        exe = folder / "fake.bat"
        exe.write_text(f'@echo off\r\n"{sys.executable}" "{folder / "fake.py"}" %*\r\n')
    else:
        exe = folder / "fake.sh"
        exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{folder / "fake.py"}" "$@"\n')
        exe.chmod(0o755)

    def mode(name: str) -> None:
        (folder / "mode.txt").write_text(name)

    mode("ok")
    return exe, mode, folder


def ffprobe_json(settings, path: Path) -> dict:
    cmd = [tool_path(settings, "ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    return json.loads(subprocess.run(cmd, check=True, capture_output=True, timeout=60).stdout)  # noqa: S603


def make_clip(settings, path: Path, kind: str, seconds: int = 3) -> None:
    """A synthetic clip in one of the old formats of the library."""
    src = ["-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={{size}}:rate={{rate}}",
           "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]

    def inputs(size, rate):
        return [a.replace("{size}", size).replace("{rate}", str(rate)) for a in src]

    if kind == "dv":  # DV in AVI, 720x576, interlaced coding, with sound
        args = [*inputs("720x576", 25), "-vf", "setsar=64/45,setfield=bff", "-c:v", "dvvideo", "-pix_fmt", "yuv420p",
                "-flags", "+ilme+ildct", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2"]
    elif kind == "msmpeg4v2":
        args = [*inputs("320x240", 15), "-c:v", "msmpeg4v2", "-c:a", "pcm_s16le"]
    elif kind == "msmpeg4v3":
        args = [*inputs("320x240", 15), "-c:v", "msmpeg4", "-c:a", "pcm_s16le"]
    elif kind == "mpeg1":
        args = [*inputs("352x288", 25), "-c:v", "mpeg1video", "-c:a", "mp2", "-f", "mpeg"]
    elif kind == "mpeg4":
        args = [*inputs("640x360", 30), "-c:v", "mpeg4", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    elif kind == "silent":  # no audio stream at all
        args = ["-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=320x240:rate=10", "-c:v", "mpeg4"]
    else:
        raise ValueError(kind)
    real_ffmpeg = tool_path(Settings(database_url="postgresql://x", data_dir=Path(".")), "ffmpeg")  # never the fake
    cmd = [real_ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args, str(path)]
    subprocess.run(cmd, check=True, timeout=120)  # noqa: S603


async def make_playback_job(engine, settings, name, kind=None, data=None, duration_ms=3000):
    aid, h, job = await make_video(engine, settings, name, data=data, duration_ms=duration_ms)
    if kind:
        make_clip(settings, settings.library_root / "VideoCore" / name, kind)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": job})  # only the copy is wanted
        job = await enqueue(conn, "make_playback", f"asset:{aid}", aid)
    return aid, h, job


# ---------------------------------------------------------------- the plain rules

def test_the_copy_lives_in_the_data_folder_by_hash(tmp_path):
    h = bytes.fromhex("ab" + "cd" + "00" * 30)
    p = playback_path(tmp_path, h)
    assert p == tmp_path / "playback" / "ab" / "cd" / f"{h.hex()}.mp4"
    assert temp_path(p, 17).name == f".{h.hex()}.17.tmp" and temp_path(p, 17).parent == p.parent


def test_time_limit_is_four_times_the_duration_at_least_ten_minutes():
    assert time_limit(None) == 7200 and time_limit(0) == 7200
    assert time_limit(60) == 600 and time_limit(150) == 600
    assert time_limit(3600) == 14400


def test_the_command_is_the_documented_one():
    cmd = playback.playback_command("ffmpeg", Path("in.avi"), Path("out.tmp"), "tt")
    joined = " ".join(cmd)
    assert cmd[:2] == ["ffmpeg", "-nostdin"] and "-progress pipe:1" in joined and "-fflags +genpts" in joined
    assert "-map 0:v:0 -map 0:a:0? -sn -dn -map_metadata -1" in joined
    assert "-c:v libx264 -preset veryfast -crf 23 -profile:v high" in joined
    assert "-c:a aac -b:a 128k -ac 2 -threads 2 -movflags +faststart -f mp4" in joined
    assert cmd[-1] == "out.tmp"
    assert video_filter("tt").startswith("yadif=mode=send_frame:deint=all,")
    for order in ("bb", "tb", "bt"):
        assert "deint=all" in video_filter(order)
    for order in ("progressive", "unknown"):
        assert "deint=interlaced" in video_filter(order)
    assert video_filter("tt").endswith("scale=trunc(iw*sar/2)*2:trunc(ih/2)*2,setsar=1,format=yuv420p")


# ---------------------------------------------------------------- real conversions

@real
@pytest.mark.parametrize("kind", ["dv", "msmpeg4v2", "msmpeg4v3", "mpeg1", "mpeg4", "silent"])
async def test_old_formats_become_h264_aac_mp4_that_plays(settings, engine, kind):
    name = {"dv": "dv.avi", "msmpeg4v2": "v2.avi", "msmpeg4v3": "v3.avi", "mpeg1": "m1.mpg"}.get(kind, f"{kind}.mp4")
    aid, h, job = await make_playback_job(engine, settings, name, kind)
    src = ffprobe_json(settings, settings.library_root / "VideoCore" / name)
    t0 = time.monotonic()
    r = await run_until_settled(settings, engine, job)
    took = time.monotonic() - t0
    assert (r.status, r.error_code) == ("done", None), r
    dest = playback_path(settings.data_dir, h)
    assert dest.is_file() and not list(dest.parent.glob("*.tmp"))
    out = ffprobe_json(settings, dest)
    video = next(s for s in out["streams"] if s["codec_type"] == "video")
    audio = [s for s in out["streams"] if s["codec_type"] == "audio"]
    assert (video["codec_name"], video["pix_fmt"], video.get("field_order", "progressive")) == ("h264", "yuv420p", "progressive")
    assert video["sample_aspect_ratio"] == "1:1" if "sample_aspect_ratio" in video else True
    assert video["width"] % 2 == 0 and video["height"] % 2 == 0
    sv = next(s for s in src["streams"] if s["codec_type"] == "video")
    num, den = (int(x) for x in sv.get("sample_aspect_ratio", "1:1").replace("0:1", "1:1").split(":"))
    assert video["width"] == int(sv["width"] * num / den / 2) * 2  # displayed size, square pixels, no scaling down
    assert video["height"] == sv["height"] // 2 * 2
    assert abs(float(out["format"]["duration"]) - float(src["format"]["duration"])) < 0.5
    if any(s["codec_type"] == "audio" for s in src["streams"]):
        assert [a["codec_name"] for a in audio] == ["aac"]
    else:
        assert audio == []
    assert not any(s["codec_type"] not in ("video", "audio") for s in out["streams"])
    head = dest.read_bytes()[:4096]  # +faststart: the moov box comes before the media data
    assert head.find(b"moov") != -1 and head.find(b"moov") < (head.find(b"mdat") if b"mdat" in head else 10**9)
    got = await row(engine, "SELECT playback_at, playback_error FROM assets WHERE id = :i", i=aid)
    assert got.playback_at is not None and got.playback_error is None
    print(f"CONVERT {kind}: {took:.1f}s for {float(src['format']['duration']):.1f}s of video")  # noqa: T201


@real
async def test_the_dv_clip_is_deinterlaced_and_made_16_9_square(settings, engine):
    aid, h, job = await make_playback_job(engine, settings, "dv169.avi", "dv")
    assert (await run_until_settled(settings, engine, job)).status == "done"
    out = ffprobe_json(settings, playback_path(settings.data_dir, h))
    video = next(s for s in out["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (1024, 576)  # 16:9 DV: square pixels, never 720


@real
async def test_a_file_that_is_no_video_is_cannot_convert_without_retry(settings, engine):
    aid, h, job = await make_playback_job(engine, settings, "notavideo.avi", data=b"this is not a video at all")
    r = await run_until_settled(settings, engine, job)
    assert (r.status, r.error_code, r.attempts) == ("failed", "cannot_convert", 1)
    got = await row(engine, "SELECT playback_at, playback_error FROM assets WHERE id = :i", i=aid)
    assert (got.playback_at, got.playback_error) == (None, "cannot_convert")
    assert not playback_path(settings.data_dir, h).exists()


# ---------------------------------------------------------------- failures and limits (fake ffmpeg)

async def test_missing_file_is_file_missing_and_sets_nothing(settings, engine, fake_ffmpeg):
    exe, _, _ = fake_ffmpeg
    s = with_tools(settings, exe)
    aid, _, job = await make_playback_job(engine, s, "gone_pb.mp4", data=None)
    r = await run_until_settled(s, engine, job)
    assert (r.status, r.error_code) == ("failed", "file_missing")
    got = await row(engine, "SELECT playback_at, playback_error FROM assets WHERE id = :i", i=aid)
    assert (got.playback_at, got.playback_error) == (None, None)  # still pending


async def test_missing_tools_fail_without_retry_and_stay_pending(settings, engine, tmp_path):
    s = settings.model_copy(update={"ffmpeg": str(tmp_path / "no" / "ffmpeg.exe")})
    aid, _, job = await make_playback_job(engine, s, "tools_pb.mp4", data=b"x" * 10)
    r = await run_until_settled(s, engine, job)
    assert (r.status, r.error_code, r.attempts) == ("failed", "video_tools_missing", 1)
    got = await row(engine, "SELECT playback_at, playback_error FROM assets WHERE id = :i", i=aid)
    assert (got.playback_at, got.playback_error) == (None, None)


@real
async def test_ffmpeg_failing_on_a_readable_file_is_cannot_convert(settings, engine, fake_ffmpeg):
    exe, mode, _ = fake_ffmpeg
    mode("fail")
    s = settings.model_copy(update={"ffmpeg": str(exe)})  # the real ffprobe, a failing ffmpeg
    aid, h, job = await make_playback_job(engine, s, "fails_pb.mp4", "mpeg4")
    r = await run_until_settled(s, engine, job)
    assert (r.status, r.error_code, r.attempts) == ("failed", "cannot_convert", 1)
    got = await row(engine, "SELECT playback_at, playback_error FROM assets WHERE id = :i", i=aid)
    assert (got.playback_at, got.playback_error) == (None, "cannot_convert")


@real
async def test_a_conversion_past_the_limit_is_timed_out_and_leaves_no_file(settings, engine, fake_ffmpeg, monkeypatch):
    exe, mode, folder = fake_ffmpeg
    mode("slow")
    monkeypatch.setattr(playback, "time_limit", lambda _d: 1.0)
    s = settings.model_copy(update={"ffmpeg": str(exe)})
    aid, h, job = await make_playback_job(engine, s, "slow_pb.mp4", "mpeg4")
    r = await run_until_settled(s, engine, job)
    assert (r.status, r.error_code, r.attempts) == ("failed", "timed_out", 1)
    got = await row(engine, "SELECT playback_at, playback_error FROM assets WHERE id = :i", i=aid)
    assert (got.playback_at, got.playback_error) == (None, "timed_out")
    dest = playback_path(s.data_dir, h)
    assert not dest.exists() and not list(dest.parent.glob("*.tmp")) if dest.parent.exists() else True
    assert not (folder / "finished.txt").exists()  # ffmpeg was killed, not waited for


@real
async def test_progress_is_sent_with_the_heartbeat(settings, engine, fake_ffmpeg, monkeypatch):
    exe, mode, _ = fake_ffmpeg
    mode("slow")
    monkeypatch.setattr(handlers_module, "PLAYBACK_BEAT_SECONDS", 0.3)
    monkeypatch.setattr(handlers_module, "PLAYBACK_POLL_SECONDS", 0.1)
    monkeypatch.setattr(playback, "time_limit", lambda _d: 4.0)
    s = settings.model_copy(update={"ffmpeg": str(exe)})
    aid, _, job = await make_playback_job(engine, s, "progress_pb.mp4", "mpeg4")
    await run_until_settled(s, engine, job)
    progress = (await row(engine, "SELECT progress FROM jobs WHERE id = :i", i=job)).progress
    assert progress["done"] == 2.5 and progress["total"] == 3.0


@real
async def test_a_cancelled_job_kills_ffmpeg_and_removes_the_partial_file(settings, engine, fake_ffmpeg):
    exe, mode, folder = fake_ffmpeg
    mode("slow")
    s = settings.model_copy(update={"ffmpeg": str(exe)})
    aid, h, job = await make_playback_job(engine, s, "cancel_pb.mp4", "mpeg4")
    async with engine.begin() as conn:
        row_ = (await conn.execute(text("SELECT * FROM claim_jobs('nas', ARRAY['make_playback'], 1, NULL)"))).mappings().one()
    ctx = JobContext(job_id=row_["id"], job_type="make_playback", asset_id=aid, payload={}, settings=s,
                     engine=engine, lease_token=row_["lease_token"])
    task = asyncio.create_task(handlers_module.make_playback(ctx))
    dest = playback_path(s.data_dir, h)
    for _ in range(100):  # wait until ffmpeg wrote its first bytes
        await asyncio.sleep(0.1)
        if list(dest.parent.glob("*.tmp")) if dest.parent.exists() else False:
            break
    else:
        pytest.fail("the conversion did not start")
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not list(dest.parent.glob("*.tmp")) and not dest.exists()
    await asyncio.sleep(1.0)
    assert not (folder / "finished.txt").exists()
    assert (await row(engine, "SELECT playback_at FROM assets WHERE id = :i", i=aid)).playback_at is None


# ---------------------------------------------------------------- the lane

async def test_the_main_loop_never_claims_playback_jobs(settings, engine):
    runner = JobRunner(settings, engine, dict(HANDLERS))
    assert "make_playback" in runner.handlers and "make_playback" not in runner.claimable_types()
    assert "make_previews" in runner.claimable_types()


async def test_playback_runs_one_at_a_time_and_does_not_block_other_jobs(settings, engine):
    log: list[tuple[str, str]] = []
    running = {"n": 0, "max": 0}

    async def slow_playback(ctx):
        running["n"] += 1
        running["max"] = max(running["max"], running["n"])
        log.append(("start", str(ctx.asset_id)))
        try:
            await asyncio.sleep(0.6)
        finally:  # a handler cancelled under load (lease lost) is no longer running
            running["n"] -= 1
        async with ctx.finish():
            pass

    async def quick_previews(ctx):
        log.append(("previews", str(ctx.asset_id)))
        async with ctx.finish():
            pass

    ids = []
    for n in range(3):
        aid, _, job = await make_video(engine, settings, f"lane{n}.mp4", data=None)
        ids.append((aid, job))
    async with engine.begin() as conn:
        for aid, _ in ids:
            await enqueue(conn, "make_playback", f"asset:{aid}", aid)
    runner = JobRunner(settings, engine, {"make_playback": slow_playback, "make_previews": quick_previews})
    task = asyncio.create_task(runner.run())
    try:
        async with asyncio.timeout(20):
            while True:
                async with engine.connect() as conn:
                    n = (await conn.execute(text(
                        "SELECT count(*) FROM jobs WHERE job_type IN ('make_playback', 'make_previews')"
                        " AND asset_id = ANY(CAST(:a AS bigint[])) AND status = 'done'"), {"a": [a for a, _ in ids]})).scalar_one()
                if n == 6:
                    break
                await asyncio.sleep(0.1)
    finally:
        runner.stop()
        await task
    assert running["max"] == 1  # one conversion at a time
    first_start = next(i for i, e in enumerate(log) if e[0] == "start")
    assert [e for e in log[first_start:first_start + 4] if e[0] == "previews"]  # previews went on meanwhile


# ---------------------------------------------------------------- queueing

async def test_queue_helper_rules(settings, engine):
    new, _, j1 = await make_video(engine, settings, "q_new.mp4", data=None)
    failed, _, j2 = await make_video(engine, settings, "q_failed.mp4", data=None)
    made, _, j3 = await make_video(engine, settings, "q_made.mp4", data=None)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE assets SET playback_error = 'cannot_convert' WHERE id = :a"), {"a": failed})
        await conn.execute(text("UPDATE assets SET playback_at = now() WHERE id = :a"), {"a": made})
        for a in (new, failed, made):
            await handlers_module.queue_playback_if_new(conn, a)
        for a in (new, failed, made):
            await handlers_module.queue_playback_if_new(conn, a)  # twice: still one live job
        got = {
            a: (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'make_playback' AND asset_id = :a"), {"a": a})).scalar_one()
            for a in (new, failed, made)
        }
    assert got == {new: 1, failed: 0, made: 0}


async def test_a_job_for_an_image_is_refused_by_the_database(settings, engine):
    async with engine.begin() as conn:
        img = (await conn.execute(text(
            "INSERT INTO assets (content_hash, byte_size, mime_type) VALUES (:h, 1, 'image/jpeg') RETURNING id"),
            {"h": os.urandom(32)})).scalar_one()
    with pytest.raises(Exception, match="only made for videos"):
        async with engine.begin() as conn:
            await enqueue(conn, "make_playback", f"asset:{img}", img)
