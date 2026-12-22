# ruff: noqa: E501, S603, S607
"""Videos in backend/sync (docs/architecture.md "Videos"): file types, `asset_type`, ffprobe metadata,
date and place claims, and the failure outcomes of `extract_metadata`.

Three groups:
- pure tests (ffprobe's JSON written by hand, no program needed);
- database tests with a fake ffprobe (`video.run_ffprobe` replaced), which run everywhere;
- tests with real synthetic clips made by ffmpeg (`testsrc`), which skip clearly when ffmpeg or
  ffprobe is not installed (MM_FFMPEG / MM_FFPROBE, `D:\\MediaManagerData\\tools\\ffmpeg\\bin`, or PATH).

All files are synthetic; nothing here reads a real library.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import stat
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import text

from backend.core.jobs import JobContext, JobError, claim_jobs, fail_job
from backend.sync import video
from backend.sync.handlers import HANDLERS
from backend.sync.library import SourceInfo
from backend.sync.paths import (
    IMAGE_MIME,
    VIDEO_MIME,
    asset_type_for,
    is_image_name,
    is_media_name,
    is_video_name,
    mime_for,
)
from backend.sync.scanner import ScanOptions, scan_library
from backend.sync.tags import derive_tags
from backend.sync.visibility import is_hidden

from .conftest import file_state, make_image, rows, scalar

OPT = ScanOptions(quiet_seconds=0)
NOW = datetime(2026, 12, 22, 12, 0, 0)
JERUSALEM = "Asia/Jerusalem"
MOV_FORMAT = "mov,mp4,m4a,3gp,3g2,mj2"


def zone(name: str):
    z = video.video_zone(name)
    if z is None:
        pytest.skip(f"no time zone database for {name} (install the tzdata package)")
    return z


# ---------------------------------------------------------------- file types


def test_video_extensions_and_mime_types_match_the_contract():
    assert VIDEO_MIME == {
        "mp4": "video/mp4",
        "m4v": "video/x-m4v",
        "mov": "video/quicktime",
        "3gp": "video/3gpp",
        "avi": "video/x-msvideo",
        "mkv": "video/x-matroska",
        "mts": "video/mp2t",
        "m2ts": "video/mp2t",
        "wmv": "video/x-ms-wmv",
        "mpg": "video/mpeg",
        "mpeg": "video/mpeg",
    }
    assert not set(VIDEO_MIME) & set(IMAGE_MIME)
    for name, mime in (("Clip.MP4", "video/mp4"), ("a.MOV", "video/quicktime"), ("x.M2TS", "video/mp2t")):
        assert is_video_name(name) and is_media_name(name) and not is_image_name(name)
        assert mime_for(name) == mime and asset_type_for(name) == "video"
    assert asset_type_for("a.jpg") == "image" and mime_for("a.jpg") == "image/jpeg"
    # Not imported: camera side files, DVD files, hidden files and the app's temporary files.
    for name in ("a.thm", "a.lrv", "VTS_01_1.vob", "a.txt", "a", ".hidden.mp4", "._clip.mov", ".mm-123.tmp"):
        assert not is_media_name(name), name
    assert asset_type_for("a.txt") == "image" and mime_for("a.txt") == "application/octet-stream"


# ---------------------------------------------------------------- pure: places and times


def test_iso6709_forms():
    assert video.parse_iso6709("+48.8584+002.2945+0035.000/") == pytest.approx((48.8584, 2.2945))
    assert video.parse_iso6709("+37.4220-122.0841/") == pytest.approx((37.4220, -122.0841))
    assert video.parse_iso6709("-33.8688+151.2093CRSWGS_84/") == pytest.approx((-33.8688, 151.2093))
    assert video.parse_iso6709("+4851.504+00217.670/") == pytest.approx((48.8584, 2.2945), abs=1e-4)  # DDMM.mmm
    assert video.parse_iso6709("+485130+0021740/") == pytest.approx((48 + 51 / 60 + 30 / 3600, 2 + 17 / 60 + 40 / 3600))
    for bad in (
        "",
        "garbage",
        "+00.0000+000.0000/",  # no fix
        "+91.0000+002.0000/",  # latitude out of range
        "+48.0000+181.0000/",  # longitude out of range
        "+4861.000+00217.000/",  # 61 minutes
        "+48.8584/",  # no longitude
        "+4.8+002.2945/",  # a number of digits no form allows
    ):
        assert video.parse_iso6709(bad) is None, bad


def test_creation_time_of_mp4_and_mov_is_utc_turned_into_local_time():
    z = zone(JERUSALEM)
    ct = lambda v, **kw: video.claim_time(v, utc_by_format=True, zone=z, now=NOW, **kw)  # noqa: E731
    assert ct("2021-07-04T11:22:33.000000Z") == (datetime(2021, 7, 4, 14, 22, 33), 180)  # summer time
    assert ct("2021-01-04T11:22:33Z") == (datetime(2021, 1, 4, 13, 22, 33), 120)  # winter time
    assert ct("2021-07-04 11:22:33") == (datetime(2021, 7, 4, 14, 22, 33), 180)  # no marker: UTC by the format
    # A value with its own offset is local time and keeps it.
    assert ct("2021-07-04T14:22:33+0300") == (datetime(2021, 7, 4, 14, 22, 33), 180)
    assert ct("2021-07-04T14:22:33-05:00") == (datetime(2021, 7, 4, 14, 22, 33), -300)
    # The end of the day changes the date, which is the point of the conversion.
    assert ct("2021-07-04T22:30:00Z") == (datetime(2021, 7, 5, 1, 30, 0), 180)


def test_creation_time_of_other_formats_is_local_time_as_written():
    z = zone(JERUSALEM)
    ct = lambda v: video.claim_time(v, utc_by_format=False, zone=z, now=NOW)  # noqa: E731
    assert ct("2019-03-04 08:09:10") == (datetime(2019, 3, 4, 8, 9, 10), None)
    assert ct("2019-03-04T08:09:10.000000Z") == (datetime(2019, 3, 4, 8, 9, 10), None)  # ffprobe adds a Z: still as written
    assert ct("2019-03-04T08:09:10+0200") == (datetime(2019, 3, 4, 8, 9, 10), 120)


def test_implausible_creation_times_are_unknown():
    z = zone(JERUSALEM)
    for utc in (True, False):
        ct = lambda v, utc=utc: video.claim_time(v, utc_by_format=utc, zone=z, now=NOW)  # noqa: E731
        assert ct("1904-01-01T00:00:00Z") is None  # the empty value of QuickTime
        assert ct("1970-01-01T00:00:00.000000Z") is None  # the empty value of everything else
        assert ct("1979-12-31T23:59:59Z") is None
        assert ct("2026-12-24T12:00:01Z") is None  # more than a day ahead
        assert ct("2026-12-23T00:00:00Z") is not None  # within a day: a clock a little fast
        for junk in ("", "yesterday", "2021-13-01T00:00:00Z", "2021-02-30T00:00:00Z", "0000-00-00T00:00:00Z", "2021-07-04"):
            assert ct(junk) is None, junk
    # The server's own zone (no name) works and gives some offset.
    got = video.claim_time("2021-07-04T11:22:33Z", utc_by_format=True, zone=None, now=NOW)
    assert got is not None and got[1] is not None and abs(got[1]) <= 840


def test_an_unknown_time_zone_falls_back_to_the_servers_own():
    assert video.video_zone("") is None and video.video_zone(None) is None
    assert video.video_zone("Not/AZone") is None


# ---------------------------------------------------------------- pure: ffprobe's answer


def probe(
    *,
    w=1920,
    h=1080,
    rotation=None,
    rotate_tag=None,
    sar=None,
    duration="12.345",
    stream_duration=None,
    fmt=MOV_FORMAT,
    vcodec="h264",
    acodec="aac",
    ftags=None,
    vtags=None,
    extra_streams=(),
):
    vs = {"index": 0, "codec_type": "video", "codec_name": vcodec, "width": w, "height": h}
    if sar:
        vs["sample_aspect_ratio"] = sar
    if stream_duration:
        vs["duration"] = stream_duration
    if rotation is not None:
        vs["side_data_list"] = [{"side_data_type": "Display Matrix", "rotation": rotation}]
    tags = dict(vtags or {})
    if rotate_tag is not None:
        tags["rotate"] = str(rotate_tag)
    if tags:
        vs["tags"] = tags
    streams = [vs]
    if acodec:
        streams.append({"index": 1, "codec_type": "audio", "codec_name": acodec})
    streams.extend(extra_streams)
    f = {"format_name": fmt}
    if duration:
        f["duration"] = duration
    if ftags:
        f["tags"] = ftags
    return {"streams": streams, "format": f}


def meta(p, path="2021/07/04/clip.mp4", **kw):
    return video.video_metadata(p, path, now=NOW, zone=kw.pop("zone", None), **kw)


def test_size_duration_and_codecs():
    md = meta(probe())
    assert (md.width, md.height, md.orientation) == (1920, 1080, 1)
    assert (md.duration_ms, md.video_codec, md.audio_codec) == (12345, "h264", "aac")
    assert md.readable and md.mime_type is None  # the MIME type follows the extension, never the content
    assert meta(probe(acodec=None)).audio_codec is None
    # Duration: the format's, else the stream's; zero, missing or absurd is unknown.
    assert meta(probe(duration=None, stream_duration="3.5")).duration_ms == 3500
    assert meta(probe(duration="0.0004")).duration_ms is None
    assert meta(probe(duration="N/A")).duration_ms is None
    assert meta(probe(duration="99999999999")).duration_ms is None
    assert meta(probe(duration=None)).duration_ms is None


@pytest.mark.parametrize(
    ("rotation", "tag", "turn", "orientation", "size"),
    [
        (None, None, 0, 1, (1920, 1080)),
        (0, None, 0, 1, (1920, 1080)),
        (-90, None, 90, 6, (1080, 1920)),  # ffprobe says counter-clockwise: -90 is a quarter clockwise
        (90, None, 270, 8, (1080, 1920)),
        (180, None, 180, 3, (1920, 1080)),
        (-180, None, 180, 3, (1920, 1080)),
        (-270, None, 270, 8, (1080, 1920)),
        (-91.2, None, 90, 6, (1080, 1920)),  # rounded to the nearest quarter
        (None, 90, 90, 6, (1080, 1920)),  # the older `rotate` tag is clockwise
        (None, 270, 270, 8, (1080, 1920)),
        (None, 180, 180, 3, (1920, 1080)),
        (None, "abc", 0, 1, (1920, 1080)),
    ],
)
def test_rotation_is_normalised_and_the_size_is_as_displayed(rotation, tag, turn, orientation, size):
    p = probe(rotation=rotation, rotate_tag=tag)
    assert video.rotation_clockwise(p["streams"][0]) == turn
    md = meta(p)
    assert md.orientation == orientation and (md.width, md.height) == size


def test_non_square_pixels_are_displayed_square():
    md = meta(probe(w=720, h=576, sar="16:15", vcodec="mpeg2video", fmt="mpeg"))
    assert (md.width, md.height) == (768, 576)
    assert (meta(probe(w=720, h=576, sar="1:1")).width, meta(probe(w=720, h=576, sar="0:1")).width) == (720, 720)
    assert (meta(probe(w=720, h=576, sar="N/A")).width) == 720
    both = meta(probe(w=720, h=576, sar="16:15", rotation=-90))  # square first, then turned
    assert (both.width, both.height, both.orientation) == (576, 768, 6)


def test_a_file_without_a_video_stream_is_unreadable():
    for p in (
        {"streams": [{"codec_type": "audio", "codec_name": "aac"}], "format": {}},
        {"streams": [], "format": {}},
        {"format": {}},
        {"streams": [{"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}}]},
    ):
        with pytest.raises(video.VideoUnreadable):
            meta(p)
    # The cover picture is skipped, the real video stream is used.
    cover = {"index": 2, "codec_type": "video", "codec_name": "mjpeg", "width": 10, "height": 10, "disposition": {"attached_pic": 1}}
    md = meta(probe(extra_streams=[cover]))
    assert (md.width, md.height) == (1920, 1080)


def test_camera_from_the_tags_of_apple_android_and_plain_files():
    apple = meta(probe(ftags={"com.apple.quicktime.make": "Apple", "com.apple.quicktime.model": "iPhone 12"}))
    assert (apple.camera_make, apple.camera_model) == ("Apple", "iPhone 12")
    android = meta(probe(ftags={"com.android.manufacturer": "Google", "com.android.model": "Pixel 6"}))
    assert (android.camera_make, android.camera_model) == ("Google", "Pixel 6")
    plain = meta(probe(ftags={"MAKE": "ACME", "Model": "Cam 1\x00"}))  # keys in any case, control characters removed
    assert (plain.camera_make, plain.camera_model) == ("ACME", "Cam 1")
    assert (meta(probe()).camera_make, meta(probe()).camera_model) == (None, None)


def claims(md):
    return {c.source: (c.taken_at, c.precision, c.utc_offset_minutes) for c in md.dates}


def test_the_quicktime_creation_date_wins_and_keeps_its_offset():
    z = zone(JERUSALEM)
    p = probe(
        ftags={
            "com.apple.quicktime.creationdate": "2021-07-04T14:22:33+0300",
            "creation_time": "2021-07-04T11:22:30.000000Z",
        }
    )
    c = claims(meta(p, "2021/07/04/IMG_1.MOV", zone=z))
    assert c["video_tags"] == (datetime(2021, 7, 4, 14, 22, 33), "second", 180)
    assert c["folder"][0] == datetime(2021, 7, 4)


def test_creation_time_order_format_then_stream():
    z = zone(JERUSALEM)
    both = probe(ftags={"creation_time": "2021-07-04T11:00:00Z"}, vtags={"creation_time": "2021-07-04T10:00:00Z"})
    assert claims(meta(both, zone=z))["video_tags"][0] == datetime(2021, 7, 4, 14, 0, 0)
    only_stream = probe(vtags={"creation_time": "2021-07-04T10:00:00Z"})
    assert claims(meta(only_stream, zone=z))["video_tags"][0] == datetime(2021, 7, 4, 13, 0, 0)
    # A value that is unusable falls through to the next one.
    fallback = probe(ftags={"creation_time": "1904-01-01T00:00:00Z"}, vtags={"creation_time": "2021-07-04T10:00:00Z"})
    assert claims(meta(fallback, zone=z))["video_tags"][0] == datetime(2021, 7, 4, 13, 0, 0)


def test_other_containers_use_the_value_as_written():
    z = zone(JERUSALEM)
    for fmt in ("avi", "matroska,webm", "mpegts", "asf", "mpeg"):
        md = meta(probe(fmt=fmt, ftags={"creation_time": "2019-03-04 08:09:10"}), "2019/03/04/a.avi", zone=z)
        assert claims(md)["video_tags"] == (datetime(2019, 3, 4, 8, 9, 10), "second", None), fmt


def test_empty_and_future_dates_make_no_claim_and_the_names_still_do():
    z = zone(JERUSALEM)
    md = meta(probe(ftags={"creation_time": "1970-01-01T00:00:00.000000Z"}), "2020/05/IMG_20200517_142211.mp4", zone=z)
    c = claims(md)
    assert "video_tags" not in c
    assert c["file_name"] == (datetime(2020, 5, 17, 14, 22, 11), "second", None)
    assert c["folder"] == (datetime(2020, 5, 1), "month", None)
    md = meta(probe(ftags={"creation_time": "2030-01-01T00:00:00Z"}), "2020/a.mp4", zone=z)
    assert set(claims(md)) == {"folder"}  # the year folder is all that is left


def test_a_date_after_the_folders_period_is_dropped_and_a_clock_reset_is_unknown():
    z = zone(JERUSALEM)
    late = meta(probe(ftags={"creation_time": "2021-09-01T10:00:00Z"}), "2021/07/04/a.mp4", zone=z)
    assert "video_tags" not in claims(late) and claims(late)["folder"][0] == datetime(2021, 7, 4)
    reset = meta(probe(ftags={"creation_time": "2000-01-01T00:00:00Z"}), "2015/06/a.mp4", zone=z)
    assert "video_tags" not in claims(reset)  # 1 January after midnight in the wrong year: the clock was lost
    older = meta(probe(ftags={"creation_time": "2015-03-02T10:00:00Z"}), "2015/06/a.mp4", zone=z)
    assert claims(older)["video_tags"][0] == datetime(2015, 3, 2, 12, 0, 0)  # earlier than its folder: kept


def test_place_from_the_location_tags():
    iso = "+48.8584+002.2945+0035.000/"
    for tags in (
        {"com.apple.quicktime.location.ISO6709": iso},
        {"location": iso},
        {"location-eng": iso},
        {"LOCATION": iso},
    ):
        md = meta(probe(ftags=tags))
        assert [(c.source, round(c.lat, 4), round(c.lon, 4)) for c in md.locations] == [("video_gps", 48.8584, 2.2945)], tags
    assert meta(probe(vtags={"location": iso})).locations[0].source == "video_gps"  # a stream tag counts too
    for bad in ("+00.0000+000.0000/", "nonsense", "+95.0+002.0/", ""):
        assert meta(probe(ftags={"location": bad})).locations == [], bad
    assert meta(probe()).locations == []


# ---------------------------------------------------------------- running ffprobe


def settings_with(settings, **attrs):
    s = copy.copy(settings)
    for k, v in attrs.items():
        setattr(s, k, v)
    return s


def write_script(path: Path, *, exit_code: int = 0, stdout_file: Path | None = None, sleep: float = 0) -> Path:
    """A stand-in for ffprobe: prints a file, waits, exits with a code. `.bat` on Windows, `sh` elsewhere."""
    if os.name == "nt":
        lines = ["@echo off"]
        if sleep:
            lines.append(f"ping -n {int(sleep) + 1} 127.0.0.1 >nul")
        if stdout_file:
            lines.append(f'type "{stdout_file}"')
        lines.append(f"exit /b {exit_code}")
        path = path.with_suffix(".bat")
        path.write_text("\r\n".join(lines) + "\r\n")
    else:
        lines = ["#!/bin/sh"]
        if sleep:
            lines.append(f"sleep {sleep}")
        if stdout_file:
            lines.append(f'cat "{stdout_file}"')
        lines.append(f"exit {exit_code}")
        path.write_text("\n".join(lines) + "\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_ffprobe_outcomes_of_the_subprocess(settings, tmp_path):
    target = make_image(tmp_path / "x.bin", 1)  # any file; the stand-in does not read it
    out = tmp_path / "out.json"
    out.write_text(json.dumps(probe()))
    ok = settings_with(settings, ffprobe=str(write_script(tmp_path / "ok", stdout_file=out)))
    assert video.run_ffprobe(ok, str(target))["format"]["format_name"] == MOV_FORMAT

    missing = settings_with(settings, ffprobe=str(tmp_path / "no-such-program.exe"))
    with pytest.raises(video.VideoToolMissing):
        video.run_ffprobe(missing, str(target))

    failed = settings_with(settings, ffprobe=str(write_script(tmp_path / "fail", exit_code=1)))
    with pytest.raises(video.VideoUnreadable):
        video.run_ffprobe(failed, str(target))

    out.write_text("this is not json")
    bad = settings_with(settings, ffprobe=str(write_script(tmp_path / "junk", stdout_file=out)))
    with pytest.raises(video.VideoUnreadable):
        video.run_ffprobe(bad, str(target))
    out.write_text("[1, 2]")
    with pytest.raises(video.VideoUnreadable):
        video.run_ffprobe(bad, str(target))

    slow = settings_with(settings, ffprobe=str(write_script(tmp_path / "slow", sleep=3)))
    with pytest.raises(video.VideoProbeTimeout):
        video.run_ffprobe(slow, str(target), timeout=0.5)


def test_read_video_opens_read_only_and_leaves_the_library_unchanged(settings, tmp_path):
    root = settings.library_root
    fake_video(root / "2021" / "07" / "clip.mp4", 1)
    out = tmp_path / "out.json"
    out.write_text(json.dumps(probe()))
    s = settings_with(settings, ffprobe=str(write_script(tmp_path / "ok", stdout_file=out)))
    before = file_state(root)
    src = SourceInfo(id=1, name="x", path=str(root), scope="year_folders", first_year=1997, output_dir="")
    md = video.read_video(s, src, "library", "2021/07/clip.mp4", now=NOW)
    assert md.duration_ms == 12345
    assert file_state(root) == before
    with pytest.raises(OSError):
        video.read_video(s, src, "library", "2021/07/gone.mp4", now=NOW)  # cannot be opened: a copy to skip


# ---------------------------------------------------------------- database: scanning videos


def fake_video(path: Path, seed: int, *, age: float = 3600.0) -> Path:
    """Bytes that are not a real video: enough for the scanner (hash, size) and for a fake ffprobe."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes([seed % 251]) * 64 + str(seed).encode() * 40)
    t = path.stat().st_mtime - age
    os.utime(path, (t, t))
    return path


async def scan(engine, settings, **kw):
    kw.setdefault("options", OPT)
    return await scan_library(engine, settings, **kw)


async def assets(engine):
    return {
        r["file_name"]: r
        for r in await rows(
            engine,
            """SELECT a.id, a.asset_type, a.mime_type, a.derived_from_id, a.replaces_id, f.file_name, f.relative_path
               FROM assets a JOIN asset_files f ON f.asset_id = a.id ORDER BY f.relative_path""",
        )
    }


async def test_scan_imports_videos_next_to_photos_with_the_right_type(engine, settings):
    root = settings.library_root
    make_image(root / "2021" / "07" / "p.jpg", 1)
    names = {"a.mp4": "video/mp4", "b.MOV": "video/quicktime", "c.mkv": "video/x-matroska", "d.avi": "video/x-msvideo",
             "e.3gp": "video/3gpp", "f.m2ts": "video/mp2t", "g.wmv": "video/x-ms-wmv", "h.mpeg": "video/mpeg", "i.m4v": "video/x-m4v"}
    for i, n in enumerate(names):
        fake_video(root / "2021" / "07" / n, 10 + i)
    for n in ("x.thm", "y.lrv", "z.vob", "w.txt", ".hid.mp4"):  # not imported
        fake_video(root / "2021" / "07" / n, 99)
    s1 = await scan(engine, settings)
    assert (s1.files_added, s1.files_failed, s1.status) == (10, 0, "completed")
    got = await assets(engine)
    assert set(got) == set(names) | {"p.jpg"}
    assert got["p.jpg"]["asset_type"] == "image" and got["p.jpg"]["mime_type"] == "image/jpeg"
    for n, mime in names.items():
        assert (got[n]["asset_type"], got[n]["mime_type"]) == ("video", mime), n
    # A video is queued for metadata and previews like a photo (the poster frame is made by core).
    for t in ("extract_metadata", "make_previews"):
        assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = :t", t=t) == 10
    assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type IN ('detect_faces', 'embed_image', 'describe_image', 'suggest_people')") == 0
    # The scan report records them like photos.
    assert await scalar(engine, "SELECT count(*) FROM scan_assets sa JOIN assets a ON a.id = sa.asset_id WHERE a.asset_type = 'video' AND sa.kind = 'added'") == 9

    # Idempotent: a second scan of the unchanged library changes nothing.
    snapshot = {
        t: await scalar(engine, f"SELECT count(*) FROM {t}")  # noqa: S608
        for t in ("assets", "asset_files", "jobs", "scan_assets", "folders", "scan_issues")
    }
    s2 = await scan(engine, settings)
    assert (s2.files_added, s2.files_changed, s2.files_moved, s2.files_missing, s2.files_failed) == (0, 0, 0, 0, 0)
    assert {t: await scalar(engine, f"SELECT count(*) FROM {t}") for t in snapshot} == snapshot  # noqa: S608
    assert await assets(engine) == got


async def test_a_moved_video_keeps_its_asset_and_a_new_copy_is_a_duplicate(engine, settings):
    root = settings.library_root
    fake_video(root / "2021" / "07" / "a.mp4", 1)
    await scan(engine, settings)
    before = (await assets(engine))["a.mp4"]
    (root / "2021" / "08").mkdir()
    shutil.move(root / "2021" / "07" / "a.mp4", root / "2021" / "08" / "renamed.mp4")
    s = await scan(engine, settings)
    assert (s.files_moved, s.files_added, s.files_missing) == (1, 0, 0)
    after = await assets(engine)
    assert set(after) == {"renamed.mp4"} and after["renamed.mp4"]["id"] == before["id"]
    shutil.copyfile(root / "2021" / "08" / "renamed.mp4", root / "2021" / "08" / "copy.mp4")
    os.utime(root / "2021" / "08" / "copy.mp4", (1_600_000_000, 1_600_000_000))
    s = await scan(engine, settings)
    assert s.extra["duplicates"] == 1 and await scalar(engine, "SELECT count(*) FROM assets") == 1


async def test_new_content_at_a_known_video_path_is_a_changed_video(engine, settings):
    root = settings.library_root
    p = fake_video(root / "2021" / "a.mp4", 1)
    s1 = await scan(engine, settings)
    old = await scalar(engine, "SELECT id FROM assets")
    fake_video(p, 2)  # another program saved over it
    s2 = await scan(engine, settings)
    assert s2.files_changed == 1
    new = await scalar(engine, "SELECT id FROM assets WHERE id <> :o", o=old)
    assert await scalar(engine, "SELECT replaces_id FROM assets WHERE id = :i", i=new) == old
    assert await scalar(engine, "SELECT asset_type FROM assets WHERE id = :i", i=new) == "video"
    kinds = {r["kind"] for r in await rows(engine, "SELECT kind FROM scan_assets WHERE scan_run_id = :r", r=s2.run_id)}
    assert kinds == {"changed"} and s1.run_id != s2.run_id


async def test_hidden_originals_and_pairing_work_for_videos(engine, settings):
    root = settings.library_root
    fake_video(root / "2020" / "05" / "[Originals]" / "IMG_1.mov", 1)
    fake_video(root / "2020" / "05" / "IMG_1.mov", 2)
    fake_video(root / "2020" / "05" / "[Originals]" / "only.mov", 3)
    fake_video(root / "2020" / "05" / "visible.mov", 4)
    for _ in range(2):
        await scan(engine, settings)
    assert await scalar(engine, "SELECT count(*) FROM assets WHERE asset_type = 'video'") == 4
    assert await scalar(engine, "SELECT count(*) FROM assets") == 4
    rel = {r["relative_path"]: r["in_originals"] for r in await rows(engine, "SELECT relative_path, in_originals FROM asset_files")}
    assert rel == {
        "2020/05/[Originals]/IMG_1.mov": True,
        "2020/05/IMG_1.mov": False,
        "2020/05/[Originals]/only.mov": True,
        "2020/05/visible.mov": False,
    }
    async with engine.connect() as c:
        only = await scalar(engine, "SELECT asset_id FROM asset_files WHERE file_name = 'only.mov'")
        vis = await scalar(engine, "SELECT asset_id FROM asset_files WHERE file_name = 'visible.mov'")
        assert await is_hidden(c, only) and not await is_hidden(c, vis)
    d = await rows(engine, "SELECT a.derived_from_id, f.relative_path, f.in_originals FROM assets a JOIN asset_files f ON f.asset_id = a.id WHERE a.derived_from_id IS NOT NULL")
    assert [(r["relative_path"], r["in_originals"]) for r in d] == [("2020/05/IMG_1.mov", False)]  # the earlier edit points at its original


# ---------------------------------------------------------------- database: extract_metadata


async def run_extract(engine, settings, *, retry_now=True):
    """Run every queued `extract_metadata` job through the real handler. {asset id: JobError or None}."""
    if retry_now:
        async with engine.begin() as c:
            await c.execute(text("UPDATE jobs SET run_after = now() WHERE job_type = 'extract_metadata' AND status = 'queued'"))
    out = {}
    for r in await claim_jobs(engine, ["extract_metadata"], 100):
        ctx = JobContext(
            job_id=r["id"], job_type=r["job_type"], asset_id=r["asset_id"], payload=r["payload"] or {},
            settings=settings, engine=engine, lease_token=r["lease_token"], attempt=r["attempts"],
        )
        try:
            await HANDLERS["extract_metadata"](ctx)
            out[r["asset_id"]] = None
        except JobError as e:
            await fail_job(engine, r["id"], r["lease_token"], e.code, e.message, retry=e.retry)
            out[r["asset_id"]] = e
    return out


async def requeue(engine, asset_id):
    async with engine.begin() as c:
        await c.execute(text("SELECT enqueue_job('extract_metadata', :k, CAST(:a AS bigint))"), {"k": f"asset:{asset_id}", "a": asset_id})


@pytest.fixture
def fake_probe(monkeypatch):
    """Replace ffprobe: `answers[file name]` is a dict (the JSON) or an exception to raise."""
    answers: dict = {}

    def run(settings, abs_path, *, timeout=60):
        a = answers[os.path.basename(abs_path)]
        if isinstance(a, BaseException):
            raise a
        return a

    monkeypatch.setattr(video, "run_ffprobe", run)
    return answers


def vsettings(settings, tz=JERUSALEM):
    return settings_with(settings, ffprobe="unused", video_timezone=tz)


async def one(engine, sql, **p):
    return (await rows(engine, sql, **p))[0]


async def test_extract_metadata_stores_video_columns_date_and_place(engine, settings, fake_probe):
    zone(JERUSALEM)
    root = settings.library_root
    fake_video(root / "2021" / "07" / "04" / "clip.mp4", 1)
    fake_probe["clip.mp4"] = probe(
        rotation=-90,
        ftags={"creation_time": "2021-07-04T11:22:33.000000Z", "location": "+48.8584+002.2945+0035.000/",
               "com.apple.quicktime.make": "Apple", "com.apple.quicktime.model": "iPhone 12"},
    )
    await scan(engine, settings)
    res = await run_extract(engine, vsettings(settings))
    assert list(res.values()) == [None]
    a = await one(engine, "SELECT * FROM assets")
    assert (a["asset_type"], a["mime_type"]) == ("video", "video/mp4")
    assert (a["width"], a["height"], a["orientation"]) == (1080, 1920, 6)
    assert (a["duration_ms"], a["video_codec"], a["audio_codec"]) == (12345, "h264", "aac")
    assert (a["camera_make"], a["camera_model"]) == ("Apple", "iPhone 12")
    assert a["metadata_at"] is not None and a["read_error"] is None
    assert (a["taken_at"], a["taken_precision"], a["taken_source"]) == (datetime(2021, 7, 4, 14, 22, 33), "second", "video_tags")
    d = await one(engine, "SELECT utc_offset_minutes, status FROM asset_dates WHERE source = 'video_tags'")
    assert (d["utc_offset_minutes"], d["status"]) == (180, "auto")
    assert {r["source"] for r in await rows(engine, "SELECT source FROM asset_dates")} == {"video_tags", "folder"}
    assert (round(a["lat"], 4), round(a["lon"], 4), a["location_source"]) == (48.8584, 2.2945, "video_gps")
    assert await scalar(engine, "SELECT count(*) FROM asset_locations WHERE source = 'video_gps' AND status = 'auto'") == 1
    # A new job derives tags like for a photo.
    assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = 'derive_tags'") == 1
    async with engine.begin() as c:
        assert await derive_tags(c, a["id"]) >= 2
    tags = {r["name"] for r in await rows(engine, "SELECT t.name FROM asset_tags x JOIN tags t ON t.id = x.tag_id")}
    assert {"Summer", "Afternoon"} <= tags
    # No AI job or AI data for a video.
    assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type IN ('detect_faces', 'embed_image', 'describe_image', 'suggest_people')") == 0


async def test_reading_again_changes_nothing_and_respects_decisions(engine, settings, fake_probe, user_id):
    zone(JERUSALEM)
    root = settings.library_root
    fake_video(root / "2021" / "07" / "clip.mp4", 1)
    fake_probe["clip.mp4"] = probe(ftags={"creation_time": "2021-07-04T11:22:33Z", "location": "+48.8584+002.2945/"})
    await scan(engine, settings)
    await run_extract(engine, vsettings(settings))
    snapshot = lambda: rows(engine, "SELECT source, taken_at, precision, utc_offset_minutes, status, decided_at FROM asset_dates ORDER BY source")  # noqa: E731
    first = await snapshot()
    rev = await scalar(engine, "SELECT revision FROM assets")
    asset = await scalar(engine, "SELECT id FROM assets")
    await requeue(engine, asset)
    assert (await run_extract(engine, vsettings(settings)))[asset] is None
    assert await snapshot() == first
    assert await scalar(engine, "SELECT revision FROM assets") == rev  # no claim changed, so nothing is announced
    assert await scalar(engine, "SELECT count(*) FROM asset_locations") == 1

    # A person rejects the position from the file and sets a date: both survive a new read.
    async with engine.begin() as c:
        await c.execute(text("UPDATE asset_locations SET status = 'rejected', decided_by = :u, decided_at = now() WHERE source = 'video_gps'"), {"u": user_id})
        await c.execute(
            text("INSERT INTO asset_dates (asset_id, source, taken_at, precision, status, decided_by, decided_at) VALUES (:a, 'human', '2021-07-05 10:00', 'minute', 'confirmed', :u, now())"),
            {"a": asset, "u": user_id},
        )
    await requeue(engine, asset)
    await run_extract(engine, vsettings(settings))
    assert (await one(engine, "SELECT status FROM asset_locations WHERE source = 'video_gps'"))["status"] == "rejected"
    assert await scalar(engine, "SELECT taken_source FROM assets") == "human"
    # The position disappears from the file: a rejected claim stays (a decision), an automatic one goes.
    fake_probe["clip.mp4"] = probe(ftags={"creation_time": "2021-07-04T11:22:33Z"})
    await requeue(engine, asset)
    await run_extract(engine, vsettings(settings))
    assert await scalar(engine, "SELECT count(*) FROM asset_locations WHERE source = 'video_gps' AND status = 'rejected'") == 1
    async with engine.begin() as c:
        await c.execute(text("UPDATE asset_locations SET status = 'auto', decided_by = NULL, decided_at = NULL WHERE source = 'video_gps'"))  # as undo does
    await requeue(engine, asset)
    await run_extract(engine, vsettings(settings))
    assert await scalar(engine, "SELECT count(*) FROM asset_locations") == 0
    assert await scalar(engine, "SELECT lat FROM assets") is None


async def test_dates_from_the_names_when_the_file_has_none(engine, settings, fake_probe):
    root = settings.library_root
    fake_video(root / "2020" / "05" / "VID_20200517_142211.mp4", 1)
    fake_probe["VID_20200517_142211.mp4"] = probe(ftags={"creation_time": "1904-01-01T00:00:00Z"})
    await scan(engine, settings)
    await run_extract(engine, vsettings(settings))
    a = await one(engine, "SELECT taken_at, taken_source, taken_precision FROM assets")
    assert (a["taken_at"], a["taken_source"], a["taken_precision"]) == (datetime(2020, 5, 17, 14, 22, 11), "file_name", "second")
    assert await scalar(engine, "SELECT count(*) FROM asset_dates WHERE source = 'video_tags'") == 0


async def test_no_video_stream_is_corrupt_video_and_the_job_finishes(engine, settings, fake_probe):
    root = settings.library_root
    fake_video(root / "2020" / "05" / "IMG_20200517_142211.mp4", 1)
    fake_video(root / "2020" / "05" / "good.mp4", 2)
    fake_probe["IMG_20200517_142211.mp4"] = video.VideoUnreadable()
    fake_probe["good.mp4"] = probe()
    await scan(engine, settings)
    res = await run_extract(engine, vsettings(settings))
    assert all(v is None for v in res.values())  # finished normally, no retry
    bad = await one(engine, "SELECT a.* FROM assets a JOIN asset_files f ON f.asset_id = a.id WHERE f.file_name LIKE 'IMG_%'")
    assert bad["read_error"] == "corrupt_video" and bad["metadata_at"] is not None
    assert (bad["taken_at"], bad["taken_source"]) == (datetime(2020, 5, 17, 14, 22, 11), "file_name")
    assert (bad["width"], bad["duration_ms"], bad["video_codec"]) == (None, None, None)
    good = await one(engine, "SELECT a.* FROM assets a JOIN asset_files f ON f.asset_id = a.id WHERE f.file_name = 'good.mp4'")
    assert good["read_error"] is None and good["duration_ms"] == 12345
    assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = 'extract_metadata' AND status = 'done'") == 2

    # Once a poster frame exists the mark is not set (make_previews owns clearing it).
    async with engine.begin() as c:
        await c.execute(text("UPDATE assets SET read_error = NULL, previews_at = now() WHERE id = :i"), {"i": bad["id"]})
    await requeue(engine, bad["id"])
    await run_extract(engine, vsettings(settings))
    assert await scalar(engine, "SELECT read_error FROM assets WHERE id = :i", i=bad["id"]) is None


async def test_missing_ffprobe_fails_without_retry_and_keeps_the_dates_from_the_names(engine, settings, fake_probe):
    root = settings.library_root
    fake_video(root / "2020" / "05" / "VID_20200517_142211.mp4", 1)
    fake_probe["VID_20200517_142211.mp4"] = video.VideoToolMissing()
    await scan(engine, settings)
    res = await run_extract(engine, vsettings(settings))
    (err,) = res.values()
    assert err is not None and (err.code, err.retry) == ("video_tools_missing", False)
    a = await one(engine, "SELECT metadata_at, read_error, taken_source, width FROM assets")
    assert (a["metadata_at"], a["read_error"], a["taken_source"], a["width"]) == (None, None, "file_name", None)
    j = await one(engine, "SELECT status, error_code FROM jobs WHERE job_type = 'extract_metadata'")
    assert (j["status"], j["error_code"]) == ("failed", "video_tools_missing")
    # The start-up rule queues it again once the tools work; then it reads.
    fake_probe["VID_20200517_142211.mp4"] = probe()
    asset = await scalar(engine, "SELECT id FROM assets")
    await requeue(engine, asset)
    assert (await run_extract(engine, vsettings(settings)))[asset] is None
    assert await scalar(engine, "SELECT metadata_at IS NOT NULL FROM assets")


async def test_timeout_and_unopenable_file_are_retried_io_errors(engine, settings, fake_probe):
    root = settings.library_root
    fake_video(root / "2020" / "05" / "VID_20200517_142211.mp4", 1)
    fake_probe["VID_20200517_142211.mp4"] = video.VideoProbeTimeout()
    await scan(engine, settings)
    (err,) = (await run_extract(engine, vsettings(settings))).values()
    assert (err.code, err.retry) == ("unreadable", True)
    a = await one(engine, "SELECT metadata_at, read_error, taken_source FROM assets")
    assert (a["metadata_at"], a["read_error"], a["taken_source"]) == (None, None, "file_name")
    assert (await one(engine, "SELECT status FROM jobs WHERE job_type = 'extract_metadata'"))["status"] == "queued"  # retried later
    # The file disappears: a copy that cannot be opened is also an I/O error, never corrupt_video.
    os.remove(root / "2020" / "05" / "VID_20200517_142211.mp4")
    (err,) = (await run_extract(engine, vsettings(settings))).values()
    assert (err.code, err.retry) == ("unreadable", True)
    assert await scalar(engine, "SELECT read_error FROM assets") is None


async def test_a_second_copy_is_tried_when_the_first_cannot_be_opened(engine, settings, fake_probe):
    root = settings.library_root
    a = fake_video(root / "2020" / "05" / "a.mp4", 1)
    shutil.copyfile(a, root / "2020" / "05" / "b.mp4")
    os.utime(root / "2020" / "05" / "b.mp4", (1_600_000_000, 1_600_000_000))
    fake_probe["a.mp4"] = fake_probe["b.mp4"] = probe(duration="5")
    await scan(engine, settings)
    os.remove(a)  # the first copy is gone, the second can still be read
    res = await run_extract(engine, vsettings(settings))
    assert list(res.values()) == [None]
    assert await scalar(engine, "SELECT duration_ms FROM assets") == 5000


async def test_a_video_is_never_given_ai_data_by_the_database(engine, settings, fake_probe):
    root = settings.library_root
    fake_video(root / "2020" / "a.mp4", 1)
    await scan(engine, settings)
    asset = await scalar(engine, "SELECT id FROM assets")
    for job in ("detect_faces", "embed_image", "describe_image"):
        with pytest.raises(Exception, match="not made for videos"):
            async with engine.begin() as c:
                await c.execute(text("SELECT enqueue_job(:t, 'k', CAST(:a AS bigint))"), {"t": job, "a": asset})


# ---------------------------------------------------------------- hidden videos that become visible


AI_AND_PEOPLE = "('detect_faces', 'embed_image', 'describe_image', 'suggest_people', 'answer_question')"


async def test_a_hidden_video_that_becomes_visible_gets_no_ai_jobs(engine, settings):
    from backend.sync import visibility

    root = settings.library_root
    fake_video(root / "2020" / "05" / "12" / "[Originals]" / "h.mov", 1)
    await scan(engine, settings)
    asset = await scalar(engine, "SELECT id FROM assets")
    async with engine.begin() as c:  # it has its poster frame and a date, like a processed video
        await c.execute(text("UPDATE assets SET previews_at = now() WHERE id = :a"), {"a": asset})
    async with engine.connect() as c:
        assert await visibility.is_hidden(c, asset)
    # A new copy in a visible folder makes it visible: the scan must not abort on the AI jobs.
    shutil.copyfile(root / "2020" / "05" / "12" / "[Originals]" / "h.mov", root / "2020" / "05" / "12" / "copy.mov")
    os.utime(root / "2020" / "05" / "12" / "copy.mov", (1_600_000_000, 1_600_000_000))
    s = await scan(engine, settings)
    assert (s.status, s.files_failed, s.extra["duplicates"]) == ("completed", 0, 1)
    async with engine.connect() as c:
        assert not await visibility.is_hidden(c, asset)
    assert await scalar(engine, f"SELECT count(*) FROM jobs WHERE job_type IN {AI_AND_PEOPLE}") == 0  # noqa: S608
    # The same call, made directly, queues nothing for a video except the day's place suggestions.
    async with engine.begin() as c:
        queued = await visibility.queue_visible_jobs(c, settings, asset)
    assert set(queued) <= {"suggest_places"}
    assert await scalar(engine, f"SELECT count(*) FROM jobs WHERE job_type IN {AI_AND_PEOPLE}") == 0  # noqa: S608


async def test_a_source_with_a_video_brought_back_gets_no_ai_jobs(engine, settings, tmp_path):
    from backend.sync import visibility

    from .conftest import add_source

    old = tmp_path / "old"
    fake_video(old / "2021" / "07" / "04" / "v.mp4", 1)
    make_image(old / "2021" / "07" / "04" / "p.jpg", 2)
    sid = await add_source(engine, old, name="Old")
    await scan(engine, settings, source_id=sid)
    vid = await scalar(engine, "SELECT id FROM assets WHERE asset_type = 'video'")
    pic = await scalar(engine, "SELECT id FROM assets WHERE asset_type = 'image'")
    async with engine.begin() as c:
        await c.execute(text("UPDATE assets SET previews_at = now()"))
        await c.execute(text("DELETE FROM jobs"))
        await c.execute(text("UPDATE sources SET removed_at = now() WHERE id = :i"), {"i": sid})
    async with engine.connect() as c:
        assert await visibility.is_hidden(c, vid) and await visibility.is_hidden(c, pic)
    # The same files turn up in another source: both become visible again.
    new = tmp_path / "new"
    fake_video(new / "v.mp4", 1)  # same bytes as the first video (same seed), so the same asset
    shutil.copyfile(old / "2021" / "07" / "04" / "p.jpg", new / "p.jpg")
    sid2 = await add_source(engine, new, name="New")
    r = await scan(engine, settings, source_id=sid2)
    assert (r.status, r.files_failed, r.extra["new_assets"]) == ("completed", 0, 0)
    async with engine.connect() as c:
        assert not await visibility.is_hidden(c, vid) and not await visibility.is_hidden(c, pic)
    queued = await rows(engine, "SELECT job_type, asset_id FROM jobs WHERE job_type IN ('detect_faces', 'embed_image', 'describe_image')")
    assert {(q["job_type"], q["asset_id"]) for q in queued} == {(t, pic) for t in ("detect_faces", "embed_image", "describe_image")}
    # The source itself brought back: nothing to queue, nothing aborts.
    async with engine.begin() as c:
        await c.execute(text("UPDATE sources SET removed_at = NULL WHERE id = :i"), {"i": sid})
        assert set(await visibility.queue_visible_jobs(c, settings, vid)) <= {"suggest_places"}


# ---------------------------------------------------------------- real clips made by ffmpeg


def _tool(name: str) -> str | None:
    base = os.environ.get(f"MM_{name.upper()}")
    for cand in (base, rf"D:\MediaManagerData\tools\ffmpeg\bin\{name}.exe", shutil.which(name)):
        if cand and os.path.exists(cand):
            return cand
    return None


FFMPEG, FFPROBE = _tool("ffmpeg"), _tool("ffprobe")
needs_ffmpeg = pytest.mark.skipif(
    not (FFMPEG and FFPROBE),
    reason="ffmpeg and ffprobe are not installed (MM_FFMPEG, MM_FFPROBE, D:\\MediaManagerData\\tools\\ffmpeg\\bin or PATH)",
)


def make_clip(path: Path, *, seconds: int = 2, size: str = "160x96", audio: bool = True,
              out_args: tuple[str, ...] = (), age: float = 3600.0) -> Path:
    """A synthetic clip (ffmpeg `testsrc`, optionally a sine tone), made with codecs every build has."""
    path.parent.mkdir(parents=True, exist_ok=True)
    acodec = "pcm_s16le" if path.suffix.lower() == ".avi" else "aac"
    cmd = [FFMPEG, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={size}:rate=10"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    cmd += ["-c:v", "mpeg4", "-pix_fmt", "yuv420p"] + (["-c:a", acodec] if audio else ["-an"])
    cmd += [*out_args, str(path)]
    done = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")[-500:]
    t = path.stat().st_mtime - age
    os.utime(path, (t, t))
    return path


def real_settings(settings, tz=JERUSALEM):
    return settings_with(settings, ffprobe=FFPROBE, ffmpeg=FFMPEG, video_timezone=tz)


def read_real(settings, rel: str, tz=JERUSALEM):
    root = settings.library_root
    src = SourceInfo(id=1, name="x", path=str(root), scope="year_folders", first_year=1997, output_dir="")
    return video.read_video(real_settings(settings, tz), src, "library", rel, now=datetime.now())


def raw_probe(settings, path: Path) -> dict:
    return video.run_ffprobe(real_settings(settings), str(path))


@needs_ffmpeg
def test_real_mp4_size_duration_codecs_date_and_place(settings):
    zone(JERUSALEM)
    p = make_clip(
        settings.library_root / "2021" / "07" / "04" / "clip.mp4",
        out_args=("-metadata", "creation_time=2021-07-04T11:22:33Z", "-metadata", "location=+48.8584+002.2945/"),
    )
    md = read_real(settings, "2021/07/04/clip.mp4")
    assert (md.width, md.height, md.orientation) == (160, 96, 1)
    assert md.duration_ms is not None and 1800 <= md.duration_ms <= 2300
    assert (md.video_codec, md.audio_codec) == ("mpeg4", "aac")
    c = claims(md)
    assert c["video_tags"] == (datetime(2021, 7, 4, 14, 22, 33), "second", 180)
    tags = {k.lower() for k in (raw_probe(settings, p).get("format", {}).get("tags") or {})}
    if "location" not in tags:
        pytest.skip("this ffmpeg build does not write the location tag to MP4")
    assert [(p.source, round(p.lat, 4), round(p.lon, 4)) for p in md.locations] == [("video_gps", 48.8584, 2.2945)]


@needs_ffmpeg
def test_real_mp4_without_sound_and_without_tags(settings):
    make_clip(settings.library_root / "2019" / "a.mp4", audio=False, out_args=("-map_metadata", "-1"))
    md = read_real(settings, "2019/a.mp4")
    assert md.audio_codec is None and md.video_codec == "mpeg4"
    assert set(claims(md)) - {"video_tags"} == {"folder"}


@needs_ffmpeg
def test_real_quicktime_tags_of_a_phone(settings):
    zone(JERUSALEM)
    p = make_clip(
        settings.library_root / "2021" / "07" / "IMG_0001.MOV",
        out_args=("-movflags", "use_metadata_tags",
                  "-metadata", "com.apple.quicktime.creationdate=2021-07-04T14:22:33+0300",
                  "-metadata", "com.apple.quicktime.make=Apple", "-metadata", "com.apple.quicktime.model=iPhone 12",
                  "-metadata", "com.apple.quicktime.location.ISO6709=+48.8584+002.2945+0035.000/"),
    )
    tags = {k.lower() for k in (raw_probe(settings, p).get("format", {}).get("tags") or {})}
    if "com.apple.quicktime.creationdate" not in tags:
        pytest.skip("this ffmpeg build does not write QuickTime metadata keys")
    md = read_real(settings, "2021/07/IMG_0001.MOV")
    assert claims(md)["video_tags"] == (datetime(2021, 7, 4, 14, 22, 33), "second", 180)
    assert (md.camera_make, md.camera_model) == ("Apple", "iPhone 12")
    assert [(round(p.lat, 4), round(p.lon, 4)) for p in md.locations] == [(48.8584, 2.2945)]


@needs_ffmpeg
def test_real_rotation_swaps_the_displayed_size(settings, tmp_path):
    base = make_clip(tmp_path / "base.mp4", size="160x96")
    turned = settings.library_root / "2021" / "turned.mp4"
    turned.parent.mkdir(parents=True)
    done = subprocess.run([FFMPEG, "-y", "-nostdin", "-hide_banner", "-loglevel", "error", "-display_rotation", "90",
                           "-i", str(base), "-c", "copy", str(turned)], capture_output=True, timeout=60, check=False)
    if done.returncode != 0:
        pytest.skip("this ffmpeg cannot write a display matrix (-display_rotation)")
    stream = raw_probe(settings, turned)["streams"][0]
    reported = next((s["rotation"] for s in stream.get("side_data_list", []) if "rotation" in s), None)
    if reported is None:
        pytest.skip("this ffprobe does not report the display matrix")
    md = read_real(settings, "2021/turned.mp4")
    clockwise = (-int(round(reported))) % 360  # ffprobe's angle is counter-clockwise
    assert md.orientation == {90: 6, 180: 3, 270: 8}[clockwise]
    assert (md.width, md.height) == ((96, 160) if clockwise in (90, 270) else (160, 96))
    # The picture ffmpeg itself shows has the same size.
    png = tmp_path / "frame.png"
    subprocess.run([FFMPEG, "-y", "-nostdin", "-loglevel", "error", "-i", str(turned), "-frames:v", "1", str(png)], check=True, timeout=60)
    from PIL import Image

    with Image.open(png) as im:
        assert im.size == (md.width, md.height)


@needs_ffmpeg
@pytest.mark.parametrize("name", ["a.avi", "b.mkv", "c.mov"])
def test_real_other_containers(settings, name):
    make_clip(settings.library_root / "2018" / name)
    md = read_real(settings, f"2018/{name}")
    assert (md.width, md.height) == (160, 96) and md.duration_ms and 1800 <= md.duration_ms <= 2300
    assert md.video_codec == "mpeg4"
    assert set(claims(md)) - {"video_tags"} == {"folder"}


@needs_ffmpeg
def test_real_garbage_with_a_video_name_is_unreadable(settings):
    bad = settings.library_root / "2020" / "broken.mp4"
    bad.parent.mkdir(parents=True)
    bad.write_bytes(os.urandom(4096))
    with pytest.raises(video.VideoUnreadable):
        read_real(settings, "2020/broken.mp4")
    audio_only = settings.library_root / "2020" / "sound.mp4"
    subprocess.run([FFMPEG, "-y", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=1", "-c:a", "aac", str(audio_only)], check=True, timeout=60)
    with pytest.raises(video.VideoUnreadable):
        read_real(settings, "2020/sound.mp4")


@needs_ffmpeg
def test_real_hebrew_names_and_spaces_in_the_path(settings):
    make_clip(settings.library_root / "2021" / "חופשה בים" / "סרטון קצר.mp4")
    md = read_real(settings, "2021/חופשה בים/סרטון קצר.mp4")
    assert (md.width, md.height) == (160, 96)


@needs_ffmpeg
async def test_real_scan_and_extract_end_to_end(engine, settings):
    zone(JERUSALEM)
    root = settings.library_root
    make_image(root / "2021" / "07" / "04" / "photo.jpg", 1)
    make_clip(root / "2021" / "07" / "04" / "clip.mp4", out_args=("-metadata", "creation_time=2021-07-04T11:22:33Z"))
    make_clip(root / "2021" / "07" / "04" / "other.mkv", seconds=3)
    (root / "2021" / "07" / "04" / "broken.mp4").write_bytes(os.urandom(2048))
    await scan(engine, settings)
    res = await run_extract(engine, real_settings(settings))
    assert all(v is None for v in res.values()) and len(res) == 4
    v = await one(engine, "SELECT a.* FROM assets a JOIN asset_files f ON f.asset_id = a.id WHERE f.file_name = 'clip.mp4'")
    assert (v["asset_type"], v["width"], v["height"], v["video_codec"], v["audio_codec"]) == ("video", 160, 96, "mpeg4", "aac")
    assert (v["taken_at"], v["taken_source"]) == (datetime(2021, 7, 4, 14, 22, 33), "video_tags")
    assert 1800 <= v["duration_ms"] <= 2300
    mkv = await one(engine, "SELECT a.* FROM assets a JOIN asset_files f ON f.asset_id = a.id WHERE f.file_name = 'other.mkv'")
    assert mkv["mime_type"] == "video/x-matroska" and 2800 <= mkv["duration_ms"] <= 3300
    broken = await one(engine, "SELECT a.read_error FROM assets a JOIN asset_files f ON f.asset_id = a.id WHERE f.file_name = 'broken.mp4'")
    assert broken["read_error"] == "corrupt_video"
    photo = await one(engine, "SELECT * FROM assets WHERE asset_type = 'image'")
    assert photo["duration_ms"] is None and photo["metadata_at"] is not None
    # Reading the library again changes nothing and never writes to it.
    before = file_state(root)
    s = await scan(engine, settings)
    assert (s.files_added, s.files_changed, s.files_moved, s.files_missing) == (0, 0, 0, 0)
    assert file_state(root) == before

