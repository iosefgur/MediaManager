# ruff: noqa: E501, B017, E731, UP031
from __future__ import annotations

import os
import subprocess
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.sync.library import PathOutsideLibrary, open_readonly, resolve
from backend.sync.tags import rule_tags

from .conftest import file_state, make_image, rows, scalar

# ---------------------------------------------------------------- library


def test_resolve_stays_inside(settings):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    assert resolve(settings, "2020/a.jpg") == (root / "2020" / "a.jpg").resolve()
    assert (
        resolve(settings, "2020/new/dest.jpg").parent == (root / "2020").resolve() / "new"
    )  # need not exist
    for bad in [
        "",
        "..",
        "../x",
        "2020/../../x",
        "/etc/passwd",
        "C:/x",
        "\\\\host\\share",
        "2020//a.jpg",
        "2020/./a.jpg",
        "2020\\a.jpg",
        "a\x00b",
    ]:
        with pytest.raises(PathOutsideLibrary):
            resolve(settings, bad)


@pytest.mark.skipif(os.name != "nt", reason="Windows names")
def test_windows_names_refused(settings):
    for bad in ["2020/a.jpg:stream", "2020/a.jpg.", "2020/NUL", "2020/con.jpg"]:
        with pytest.raises(PathOutsideLibrary):
            resolve(settings, bad)


def _link(target, link):
    try:
        if os.name == "nt":
            r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
            if r.returncode:
                raise OSError
        else:
            os.symlink(target, link, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create links here")


def test_links_and_junctions_leaving_the_root_are_refused(settings, tmp_path):
    outside = tmp_path / "outside"
    make_image(outside / "secret.jpg", 1)
    (settings.library_root / "2020").mkdir()
    _link(outside, settings.library_root / "2020" / "out")
    with pytest.raises(PathOutsideLibrary):
        resolve(settings, "2020/out/secret.jpg")
    with pytest.raises(PathOutsideLibrary):
        open_readonly(settings, "2020/out/secret.jpg")


def test_open_readonly_is_read_only_and_leaves_no_trace(settings):
    p = make_image(settings.library_root / "2020" / "a.jpg", 1)
    before = file_state(settings.library_root)
    with open_readonly(settings, "2020/a.jpg") as f:
        assert f.mode == "rb" and f.read(2) == b"\xff\xd8"
        with pytest.raises(Exception):
            f.write(b"x")
    assert file_state(settings.library_root) == before and p.exists()


def test_directory_is_not_openable(settings):
    (settings.library_root / "2020").mkdir()
    with pytest.raises((PathOutsideLibrary, OSError)):
        open_readonly(settings, "2020")


# ---------------------------------------------------------------- rule tags


def test_season_and_time_rules():
    d = datetime(2020, 7, 4, 14, 30)
    assert rule_tags(d, "second", 32.0) == [("Summer", "season"), ("Afternoon", "time_of_day")]
    assert rule_tags(d, "second", -33.0)[0] == ("Winter", "season")  # southern hemisphere
    assert rule_tags(d, "day", None) == [("Summer", "season")]  # no time of day without a time
    assert rule_tags(d.replace(hour=0, minute=0), "day", None) == [("Summer", "season")]
    assert rule_tags(datetime(2020, 1, 1), "year", None) == []  # a year is not a season
    assert rule_tags(datetime(2020, 12, 1), "month", None) == [("Winter", "season")]
    assert rule_tags(None, None, None) == []
    hours = {
        5: "Morning",
        11: "Morning",
        12: "Afternoon",
        16: "Afternoon",
        17: "Evening",
        20: "Evening",
        21: "Night",
        4: "Night",
        0: "Night",
    }
    for h, name in hours.items():
        assert rule_tags(datetime(2020, 6, 1, h, 5), "minute", None)[1][0] == name


@pytest.mark.asyncio
async def test_derive_tags_replaces_only_undecided_rule_rows(engine, settings, user_id):
    from backend.sync import metadata as m
    from backend.sync.tags import derive_tags

    async with engine.begin() as c:
        aid = (
            await c.execute(
                text(
                    "INSERT INTO assets (content_hash, byte_size, mime_type) VALUES (sha256('t'), 5, 'image/jpeg') RETURNING id"
                )
            )
        ).scalar_one()
        await m.store_metadata(
            c,
            aid,
            m.Metadata(dates=[m.DateClaim("exif", datetime(2020, 7, 4, 14, 30), "second")], readable=True),
        )
        assert await derive_tags(c, aid) == 2
    names = lambda: rows(
        engine,
        "SELECT t.name FROM asset_tags a JOIN tags t ON t.id = a.tag_id WHERE a.asset_id = :a ORDER BY 1",
        a=aid,
    )  # noqa: E731
    assert [r["name"] for r in await names()] == ["Afternoon", "Summer"]
    # A person rejects "Summer" and the date changes to winter: the decision stays, the rule row moves on.
    async with engine.begin() as c:
        await c.execute(
            text(
                "UPDATE asset_tags SET status = 'rejected', decided_by = :u, decided_at = clock_timestamp() "
                "WHERE asset_id = :a AND tag_id = (SELECT id FROM tags WHERE name = 'Summer')"
            ),
            {"u": user_id, "a": aid},
        )
        await c.execute(
            text(
                "UPDATE asset_dates SET taken_at = '2020-01-04 22:00', precision = 'second' WHERE asset_id = :a"
            ),
            {"a": aid},
        )
        await derive_tags(c, aid)
    got = {
        r["name"]: r
        for r in await rows(
            engine,
            "SELECT t.name, a.status FROM asset_tags a JOIN tags t ON t.id = a.tag_id WHERE a.asset_id = :a",
            a=aid,
        )
    }
    assert set(got) == {"Summer", "Winter", "Night"} and got["Summer"]["status"] == "rejected"
    async with engine.begin() as c:
        assert await derive_tags(c, aid) == 0  # idempotent


# ---------------------------------------------------------------- handlers through the real job queue


@pytest.mark.asyncio
async def test_handlers_end_to_end(engine, settings, user_id):
    from backend.core.config import Settings
    from backend.core.jobs import JobContext, claim_jobs
    from backend.sync.handlers import HANDLERS

    cs = Settings(
        database_url=settings.database_url,
        library_root=settings.library_root,
        data_dir=settings.data_dir,
        library_writable=True,
    )
    make_image(
        settings.library_root / "2020" / "05" / "17" / "IMG_1.jpg",
        1,
        exif={0x9003: "2020:05:17 14:22:11"},
        gps={1: "N", 2: (32, 5, 7), 3: "E", 4: (34, 46, 54)},
    )
    async with engine.begin() as c:
        await c.execute(text("SELECT enqueue_job('scan_library', 'library')"))

    async def run(job_type):
        (row,) = await claim_jobs(engine, [job_type], 1)
        ctx = JobContext(
            row["id"], row["job_type"], row["asset_id"], row["payload"], cs, engine, row["lease_token"]
        )
        await HANDLERS[job_type](ctx)
        assert ctx.finished

    await run("scan_library")
    assert await scalar(engine, "SELECT status FROM scan_runs") == "completed"
    await run("extract_metadata")
    a = (await rows(engine, "SELECT * FROM assets"))[0]
    assert a["taken_source"] == "exif" and a["lat"] is not None and a["width"] == 48
    await run("derive_tags")
    assert await scalar(engine, "SELECT count(*) FROM asset_tags") == 2
    # A scan job from the API names its run; a stale one does nothing.
    async with engine.begin() as c:
        rid = (
            await c.execute(
                text("INSERT INTO scan_runs (status, finished_at) VALUES ('completed', now()) RETURNING id")
            )
        ).scalar_one()
        await c.execute(
            text("SELECT enqueue_job('scan_library', 'library', NULL, CAST(:p AS jsonb))"),
            {"p": '{"scan_run_id": %d}' % rid},
        )
    await run("scan_library")
    assert await scalar(engine, "SELECT count(*) FROM scan_runs") == 2


@pytest.mark.asyncio
async def test_move_files_handler(engine, settings, user_id):
    from backend.core.config import Settings
    from backend.core.jobs import JobContext, JobError, claim_jobs
    from backend.sync.handlers import HANDLERS
    from backend.sync.scanner import ScanOptions, scan_library

    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    make_image(root / "2021" / "b.jpg", 2)
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    f = (await rows(engine, "SELECT id, revision FROM asset_files WHERE file_name = 'a.jpg'"))[0]
    dest = await scalar(engine, "SELECT id FROM folders WHERE relative_path = '2021'")
    payload = '{"moves": [{"file_id": %d, "revision": %d, "folder_id": %d}]}' % (f["id"], f["revision"], dest)

    async def run(writable):
        cs = Settings(
            database_url=settings.database_url,
            library_root=root,
            data_dir=settings.data_dir,
            library_writable=writable,
        )
        async with engine.begin() as c:
            await c.execute(
                text("SELECT enqueue_job('move_files', :k, NULL, CAST(:p AS jsonb), NULL, :u)"),
                {"k": f"request:{writable}", "p": payload, "u": user_id},
            )
        (row,) = await claim_jobs(engine, ["move_files"], 1)
        ctx = JobContext(row["id"], row["job_type"], None, row["payload"], cs, engine, row["lease_token"])
        await HANDLERS["move_files"](ctx)

    with pytest.raises(JobError) as e:
        await run(False)
    assert e.value.code == "library_read_only" and not e.value.retry
    await run(True)
    assert (root / "2021" / "a.jpg").exists() and not (root / "2020" / "a.jpg").exists()


@pytest.mark.asyncio
async def test_unreadable_image_sets_read_error_and_still_stores_name_dates(engine, settings):
    from backend.core.config import Settings
    from backend.core.jobs import JobContext, claim_jobs
    from backend.sync.handlers import HANDLERS
    from backend.sync.scanner import ScanOptions, scan_library

    root = settings.library_root
    (root / "2020" / "05").mkdir(parents=True)
    (root / "2020" / "05" / "IMG_20200517_142211.jpg").write_bytes(b"this is not an image" * 10)
    ok = make_image(root / "2020" / "05" / "fine.jpg", 1)
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    cs = Settings(database_url=settings.database_url, library_root=root, data_dir=settings.data_dir)
    for _ in range(2):
        (row,) = await claim_jobs(engine, ["extract_metadata"], 1)
        ctx = JobContext(
            row["id"], row["job_type"], row["asset_id"], row["payload"], cs, engine, row["lease_token"]
        )
        await HANDLERS["extract_metadata"](ctx)
        assert ctx.finished
    got = {
        r["file_name"]: r
        for r in await rows(
            engine,
            "SELECT f.file_name, a.read_error, a.taken_source, a.metadata_at FROM assets a JOIN asset_files f ON f.asset_id = a.id",
        )
    }
    bad = got["IMG_20200517_142211.jpg"]
    assert (
        bad["read_error"] == "corrupt_image"
        and bad["taken_source"] == "file_name"
        and bad["metadata_at"] is not None
    )
    assert got["fine.jpg"]["read_error"] is None and ok.exists()
    # A photo whose previews exist is not marked, and a later extraction never clears the mark.
    async with engine.begin() as c:
        await c.execute(text("UPDATE assets SET previews_at = now(), read_error = NULL"))
    from backend.sync.metadata import Metadata, store_metadata

    async with engine.begin() as c:
        aid = await scalar_in(c)
        await store_metadata(c, aid, Metadata(readable=False))
    assert await scalar(engine, "SELECT count(*) FROM assets WHERE read_error IS NOT NULL") == 0
    async with engine.begin() as c:
        await c.execute(
            text("UPDATE assets SET previews_at = NULL, read_error = 'image_too_large' WHERE id = :i"),
            {"i": aid},
        )
        await store_metadata(c, aid, Metadata(readable=True))
    assert await scalar(engine, "SELECT read_error FROM assets WHERE id = :i", i=aid) == "image_too_large"


async def scalar_in(conn):
    return (await conn.execute(text("SELECT min(id) FROM assets"))).scalar_one()


@pytest.mark.asyncio
async def test_unreadable_file_still_gets_dates_from_folders_and_name(engine, settings):
    from backend.core.config import Settings
    from backend.core.jobs import JobContext, JobError, claim_jobs
    from backend.sync import metadata as m
    from backend.sync.handlers import HANDLERS
    from backend.sync.scanner import ScanOptions, scan_library

    root = settings.library_root
    make_image(root / "2024" / "06" / "15" / "a.jpg", 1)
    make_image(root / "2024" / "07" / "03" / "b.jpg", 2)
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    # b.jpg has an EXIF claim from an earlier read; the share then becomes unreachable.
    b_id = await scalar(engine, "SELECT asset_id FROM asset_files WHERE file_name = 'b.jpg'")
    async with engine.begin() as c:
        await m.store_metadata(
            c, b_id, m.Metadata(dates=[m.DateClaim("exif", datetime(2024, 7, 3, 9, 30), "second")], readable=True)
        )
    (root / "2024" / "06" / "15" / "a.jpg").unlink()
    (root / "2024" / "07" / "03" / "b.jpg").unlink()
    cs = Settings(database_url=settings.database_url, library_root=root, data_dir=settings.data_dir)
    for _ in range(2):
        (row,) = await claim_jobs(engine, ["extract_metadata"], 1)
        ctx = JobContext(
            row["id"], row["job_type"], row["asset_id"], row["payload"], cs, engine, row["lease_token"]
        )
        with pytest.raises(JobError) as e:
            await HANDLERS["extract_metadata"](ctx)
        assert e.value.code == "unreadable" and e.value.retry  # still retried later
    a = (await rows(engine, "SELECT * FROM assets a WHERE id = (SELECT asset_id FROM asset_files WHERE file_name = 'a.jpg')"))[0]
    assert a["taken_source"] == "folder" and a["taken_at"] == datetime(2024, 6, 15) and a["taken_precision"] == "day"
    assert a["metadata_at"] is None  # the metadata is still to be read
    got = {
        (r["source"], r["precision"], r["taken_at"])
        for r in await rows(engine, "SELECT * FROM asset_dates WHERE asset_id = :a", a=b_id)
    }
    assert got == {
        ("exif", "second", datetime(2024, 7, 3, 9, 30)),  # kept
        ("folder", "day", datetime(2024, 7, 3)),
    }
    b = (await rows(engine, "SELECT * FROM assets WHERE id = :a", a=b_id))[0]
    assert b["taken_source"] == "exif"
    # Running it again changes nothing.
    n = await scalar(engine, "SELECT count(*) FROM asset_dates")
    async with engine.begin() as c:
        await m.store_path_dates(c, b_id, ["2024/07/03/b.jpg"], datetime(2026, 1, 1))
    assert await scalar(engine, "SELECT count(*) FROM asset_dates") == n


def test_path_date_claims_rules():
    from backend.sync.metadata import path_date_claims

    now = datetime(2026, 1, 1)
    got = {c.source: (c.taken_at, c.precision) for c in path_date_claims(["2024/06/15/IMG_20240615_101500.jpg"], now)}
    assert got == {"folder": (datetime(2024, 6, 15), "day"), "file_name": (datetime(2024, 6, 15, 10, 15), "second")}
    # A name date well after its folder is dropped; a path without dates gives nothing.
    assert [c.source for c in path_date_claims(["2024/06/15/IMG_20250101_101500.jpg"], now)] == ["folder"]
    assert path_date_claims(["misc/x.jpg"], now) == []
