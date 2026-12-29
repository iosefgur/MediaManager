"""Frames of videos for face finding (`sample_video_frames`, docs/architecture.md, "Faces in videos",
Frames). Real ffmpeg with synthetic clips (solid colours only); skipped when it is not installed."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import text

from backend.core import videofaces
from backend.core.config import Settings
from backend.core.jobs import enqueue
from backend.core.playback import playback_path
from backend.core.requeue import requeue_missing, requeue_videos
from backend.core.runner import JobRunner
from backend.core.tests.test_video import _real_tools, make_video, row, run_until_settled
from backend.core.video import tool_path

real = pytest.mark.skipif(not _real_tools(), reason="ffmpeg and ffprobe are not installed")


def _clip(path: Path, segments: list[tuple[str, int]], size: str = "160x120") -> None:
    """One H.264 clip of solid colour segments (colour, seconds), 10 frames a second."""
    s = Settings(database_url="postgresql://x", data_dir=Path("."))
    inputs, labels = [], ""
    for i, (colour, secs) in enumerate(segments):
        inputs += ["-f", "lavfi", "-i", f"color=c={colour}:size={size}:rate=10:d={secs}"]
        labels += f"[{i}]"
    cmd = [tool_path(s, "ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex",
           f"{labels}concat=n={len(segments)}:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True, timeout=120)  # noqa: S603


async def sampling_job(engine, settings, name, segments, size="160x120", duration_ms=None, copy=True):
    aid, h, job = await make_video(engine, settings, f"vf-{name}", data=None, duration_ms=duration_ms or sum(s for _, s in segments) * 1000)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": job})
        if copy:
            dest = playback_path(settings.data_dir, h)
            dest.parent.mkdir(parents=True, exist_ok=True)
            _clip(dest, segments, size)
            await conn.execute(text("UPDATE assets SET playback_at = now() WHERE id = :a"), {"a": aid})
        job = await enqueue(conn, "sample_video_frames", f"asset:{aid}", aid)
    return aid, h, job


async def detect_payload(engine, aid):
    async with engine.connect() as conn:
        return (await conn.execute(text(
            "SELECT status, payload, dedupe_key FROM jobs WHERE asset_id = :a AND job_type = 'detect_video_faces'"), {"a": aid})).all()


# ---------------------------------------------------------------- plain rules

def test_paths(tmp_path):
    h = bytes.fromhex("ab" + "cd" + "00" * 30)
    assert videofaces.frame_path(tmp_path, 7, 1500) == tmp_path / "video-frames" / "7" / "1500.jpg"
    assert videofaces.crop_path(tmp_path, h, 9) == tmp_path / "video-faces" / "ab" / "cd" / h.hex() / "9.webp"
    assert videofaces.temp_frames_dir(tmp_path, 7, 3).name == ".7.3.tmp"


def test_spread_keeps_first_and_last_in_order():
    assert videofaces.spread(list(range(10)), 10) == list(range(10))
    out = videofaces.spread(list(range(1000)), 400)
    assert len(out) == 400 and out[0] == 0 and out[-1] == 999 and out == sorted(set(out))


def test_parse_times_reads_showinfo_lines(tmp_path):
    log = tmp_path / "log.txt"
    log.write_text("banner\n[Parsed_showinfo_1 @ 0x1] n:   0 pts:  12800 pts_time:1 duration: 1\n"
                   "[Parsed_showinfo_1 @ 0x1] n:   1 pts: 140800 pts_time:11.5 duration: 1\nother pts_time:99\n")
    assert videofaces.parse_times(log) == [1.0, 11.5]
    assert videofaces.parse_times(tmp_path / "none") == []


def test_keep_frames_drops_near_identical_and_names_by_ms(tmp_path):
    for n, shade in enumerate((10, 11, 200, 201, 90), start=1):
        Image.new("RGB", (64, 48), (shade,) * 3).save(tmp_path / f"{n}.jpg")
    kept = videofaces.keep_frames(tmp_path, [1.0, 11.0, 15.0, 25.0, 35.25])
    assert [f.ms for f in kept] == [1000, 15000, 35250] and all((f.width, f.height) == (64, 48) for f in kept)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["1000.jpg", "15000.jpg", "35250.jpg"]


def test_keep_frames_without_matching_times_keeps_nothing(tmp_path):
    Image.new("RGB", (8, 8)).save(tmp_path / "1.jpg")
    assert videofaces.keep_frames(tmp_path, [1.0, 2.0]) == []


def test_clean_stale_frames_keeps_live_and_young(tmp_path):
    root = tmp_path / "video-frames"
    for name in ("1", "2", "3", ".4.9.tmp"):
        (root / name).mkdir(parents=True)
    old = time.time() - 8 * 86400
    for name in ("1", "2", ".4.9.tmp"):
        os.utime(root / name, (old, old))
    assert videofaces.clean_stale_frames(tmp_path, {2}) == 2
    assert sorted(p.name for p in root.iterdir()) == ["2", "3"]


def test_crop_is_written_beside_the_hash_and_deleted(tmp_path):
    h = os.urandom(32)
    Image.new("RGB", (320, 240), (50, 60, 70)).save(tmp_path.joinpath("f.jpg"))
    folder = videofaces.frames_dir(tmp_path, 5)
    folder.mkdir(parents=True)
    shutil.copy(tmp_path / "f.jpg", folder / "2500.jpg")
    dest = videofaces.write_face_crop(tmp_path, h, 5, 77, 2500, (0.4, 0.4, 0.2, 0.2))
    assert dest == videofaces.crop_path(tmp_path, h, 77) and dest.read_bytes()[:4] == b"RIFF"
    videofaces.delete_face_crops(tmp_path, h, [77])
    assert not dest.exists()
    videofaces.delete_frames(tmp_path, 5)
    assert not folder.exists()


# ---------------------------------------------------------------- the handler

@real
async def test_scene_changes_give_frames_and_the_detect_job(settings, engine):
    aid, _, job = await sampling_job(engine, settings, "scenes.mp4", [("black", 9), ("white", 9), ("black", 9), ("white", 9)])
    r = await run_until_settled(settings, engine, job)
    assert (r.status, r.error_code) == ("done", None)
    (status, payload, key), = await detect_payload(engine, aid)
    assert (status, key) == ("queued", f"asset:{aid}")
    assert [f["ms"] for f in payload["frames"]] == [1000, 9000, 18000, 27000]
    assert all((f["width"], f["height"]) == (160, 120) for f in payload["frames"])
    folder = videofaces.frames_dir(settings.data_dir, aid)
    assert sorted(p.name for p in folder.iterdir()) == ["1000.jpg", "18000.jpg", "27000.jpg", "9000.jpg"]
    assert not [p for p in (settings.data_dir / "video-frames").iterdir() if p.name.startswith(".")]


@real
async def test_still_clip_falls_back_to_three_frames_by_position(settings, engine):
    aid, _, job = await sampling_job(engine, settings, "still.mp4", [("gray", 36)])
    assert (await run_until_settled(settings, engine, job)).status == "done"
    (_, payload, _), = await detect_payload(engine, aid)
    assert [f["ms"] for f in payload["frames"]] == [5400, 18000, 30600]


@real
async def test_frames_are_at_most_1600_px_on_the_long_side(settings, engine):
    aid, _, job = await sampling_job(engine, settings, "wide.mp4", [("gray", 4)], size="2400x1350")
    assert (await run_until_settled(settings, engine, job)).status == "done"
    (_, payload, _), = await detect_payload(engine, aid)
    assert len(payload["frames"]) == 3 and all((f["width"], f["height"]) == (1600, 900) for f in payload["frames"])


async def test_hidden_video_and_live_detect_job_are_skipped(settings, engine):
    hidden, _, job1 = await sampling_job(engine, settings, "hid.mp4", [("red", 2)], copy=False)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE assets SET playback_at = now() WHERE id = :a"), {"a": hidden})
        await conn.execute(text("UPDATE asset_files SET status = 'missing', missing_since = now() WHERE asset_id = :a"), {"a": hidden})
    r = await run_until_settled(settings, engine, job1)
    assert r.status == "done" and await detect_payload(engine, hidden) == []
    busy, _, job2 = await sampling_job(engine, settings, "busy.mp4", [("red", 2)], copy=False)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE assets SET playback_at = now() WHERE id = :a"), {"a": busy})
        await enqueue(conn, "detect_video_faces", f"asset:{busy}", busy, {"frames": [{"ms": 1, "width": 1, "height": 1}]})
    assert (await run_until_settled(settings, engine, job2)).status == "done"
    assert len(await detect_payload(engine, busy)) == 1  # no second one


async def test_no_playback_copy_fails_without_retry(settings, engine):
    aid, _, job = await sampling_job(engine, settings, "nocopy.mp4", [("red", 2)], copy=False)
    r = await run_until_settled(settings, engine, job)
    assert (r.status, r.error_code, r.attempts) == ("failed", "playback_not_ready", 1)
    async with engine.begin() as conn:  # marked ready but the file is gone
        await conn.execute(text("UPDATE assets SET playback_at = now() WHERE id = :a"), {"a": aid})
        job = await enqueue(conn, "sample_video_frames", f"asset:{aid}", aid)
    r = await run_until_settled(settings, engine, job)
    assert (r.status, r.error_code) == ("failed", "playback_not_ready")


async def test_images_are_refused(settings, engine):
    from backend.api.tests.aihelp import make_asset  # a photo

    aid = await make_asset(engine, "img.jpg")
    async with engine.begin() as conn:
        with pytest.raises(Exception):  # noqa: B017,PT011 - the database refuses video jobs for images
            await enqueue(conn, "sample_video_frames", f"asset:{aid}", aid)


# ---------------------------------------------------------------- the lane and the queues

async def test_lane_leaves_sampling_out_while_20_detect_jobs_are_live(settings, engine):
    runner = JobRunner(settings, engine, {})
    async with engine.begin() as conn:  # jobs left by other tests
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'detect_video_faces'"))
    ids = []
    for n in range(videofaces.MAX_LIVE_DETECT_JOBS):
        aid, _, job = await make_video(engine, settings, f"cap{n}.mp4", data=None)
        ids.append(aid)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE asset_id = ANY(CAST(:a AS bigint[]))"), {"a": ids})
        for aid in ids[:-1]:
            await enqueue(conn, "detect_video_faces", f"asset:{aid}", aid, {"frames": [{"ms": 1, "width": 1, "height": 1}]})
    assert await runner._frames_waiting() is False
    async with engine.begin() as conn:
        await enqueue(conn, "detect_video_faces", f"asset:{ids[-1]}", ids[-1], {"frames": [{"ms": 1, "width": 1, "height": 1}]})
    assert await runner._frames_waiting() is True
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE asset_id = ANY(CAST(:a AS bigint[]))"), {"a": ids})


async def test_requeue_queues_sampling_only_with_the_setting_and_only_where_wanted(settings, engine):
    want, _, j1 = await make_video(engine, settings, "rq_want.mp4", data=None, previews=True)
    done, _, j2 = await make_video(engine, settings, "rq_done.mp4", data=None, previews=True)
    nocopy, _, j3 = await make_video(engine, settings, "rq_nocopy.mp4", data=None, previews=True)
    gone, _, j4 = await make_video(engine, settings, "rq_gone.mp4", data=None, previews=True, status="missing")
    nosample, _, j5 = await make_video(engine, settings, "rq_nosample.mp4", data=None, previews=True)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE id = ANY(CAST(:j AS bigint[]))"), {"j": [j1, j2, j3, j4, j5]})
        await conn.execute(text("UPDATE assets SET playback_at = now(), metadata_at = now() WHERE id = ANY(CAST(:a AS bigint[]))"),
                           {"a": [want, done, gone, nosample]})
        await conn.execute(text("UPDATE assets SET video_faces_at = now() WHERE id = :a"), {"a": done})
        await conn.execute(text("UPDATE assets SET metadata_at = now() WHERE id = :a"), {"a": nocopy})
        old = await enqueue(conn, "sample_video_frames", f"asset:{nosample}", nosample)
        await conn.execute(text("UPDATE jobs SET status = 'failed', error_code = 'cannot_sample', finished_at = now()"
                                " WHERE id = :j"), {"j": old})

    async def sampled():
        async with engine.connect() as conn:
            return sorted((await conn.execute(text(
                "SELECT asset_id FROM jobs WHERE job_type = 'sample_video_frames' AND status = 'queued'"
                " AND asset_id = ANY(CAST(:a AS bigint[]))"), {"a": [want, done, nocopy, gone, nosample]})).scalars())

    await requeue_videos(engine)
    assert await sampled() == []  # setting off
    counts = await requeue_videos(engine, video_faces=True, dry_run=True)
    assert counts["sample_video_frames"] >= 1 and await sampled() == []
    await requeue_videos(engine, video_faces=True)
    assert await sampled() == [want]
    await requeue_missing(engine, video_faces=True)  # again: not twice
    assert await sampled() == [want]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE asset_id = ANY(CAST(:a AS bigint[]))"),
                           {"a": [want, done, nocopy, gone, nosample]})


async def test_make_playback_queues_sampling_when_the_setting_is_on(settings, engine):
    from backend.core.handlers import queue_sample_if_wanted

    aid, _, job = await make_video(engine, settings, "mp_on.mp4", data=None)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE id = :j"), {"j": job})
        await conn.execute(text("UPDATE assets SET playback_at = now() WHERE id = :a"), {"a": aid})
        await queue_sample_if_wanted(conn, settings, aid)  # default: off
        assert (await conn.execute(text("SELECT count(*) FROM jobs WHERE asset_id = :a"), {"a": aid})).scalar_one() == 0
        await queue_sample_if_wanted(conn, settings.model_copy(update={"video_faces": "on"}), aid)
        assert (await conn.execute(text("SELECT job_type FROM jobs WHERE asset_id = :a"), {"a": aid})).scalars().all() == ["sample_video_frames"]
        await conn.execute(text("DELETE FROM jobs WHERE asset_id = :a"), {"a": aid})
