# ruff: noqa: E501
"""Hidden originals (jobs and flags), event tags never taken from `[Originals]`, and rule tags a person renamed."""

from __future__ import annotations

import os
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.sync import metadata as m
from backend.sync.moves import MoveRequest, move_files
from backend.sync.scanner import ScanOptions, scan_library
from backend.sync.tags import derive_tags
from backend.sync.visibility import HIDDEN_JOBS, is_hidden

from .conftest import make_image, rows, scalar

pytestmark = pytest.mark.asyncio
OPT = ScanOptions(quiet_seconds=0)


async def hidden_jobs(engine, asset_id=None):
    return {
        r["job_type"]
        for r in await rows(
            engine,
            """SELECT job_type FROM jobs WHERE job_type = ANY(CAST(:t AS text[]))
               AND (CAST(:a AS bigint) IS NULL OR asset_id = :a)""",
            t=list(HIDDEN_JOBS),
            a=asset_id,
        )
    }


async def asset_of(engine, name):
    return await scalar(engine, "SELECT asset_id FROM asset_files WHERE file_name = :n", n=name)


async def derive_all(engine):
    async with engine.begin() as c:
        for r in await rows(engine, "SELECT id FROM assets ORDER BY id"):
            await derive_tags(c, r["id"])


# ---------------------------------------------------------------- hidden photos


async def test_scan_flags_hidden_files_and_queues_no_ai_jobs(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "05" / "Trip" / "[Originals]" / "a.jpg", 1)
    make_image(root / "2020" / "05" / "Trip" / "a.jpg", 2)
    make_image(root / "2020" / "05" / "Trip" / "[Originals]" / "only.jpg", 3)
    make_image(root / "2020" / "05" / "Trip" / "visible.jpg", 4)
    for _ in range(2):  # a second scan changes nothing
        await scan_library(engine, settings, options=OPT)
    flags = {r["relative_path"]: r["in_originals"] for r in await rows(engine, "SELECT relative_path, in_originals FROM folders")}
    assert flags["2020/05/Trip/[Originals]"] is True and flags["2020/05/Trip"] is False and flags["2020/05"] is False
    files = {r["relative_path"]: r["in_originals"] for r in await rows(engine, "SELECT relative_path, in_originals FROM asset_files")}
    assert files == {
        "2020/05/Trip/[Originals]/a.jpg": True,
        "2020/05/Trip/a.jpg": False,
        "2020/05/Trip/[Originals]/only.jpg": True,
        "2020/05/Trip/visible.jpg": False,
    }
    async with engine.connect() as c:
        assert await is_hidden(c, await asset_of(engine, "only.jpg"))
        assert not await is_hidden(c, await asset_of(engine, "visible.jpg"))
    # The metadata and the previews are made for every photo, hidden or not; nothing else is queued.
    for t in ("extract_metadata", "make_previews"):
        assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = :t", t=t) == 4
    assert await hidden_jobs(engine) == set()


async def test_event_tags_never_come_from_originals_folders(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "[Originals]" / "x.jpg", 1)
    make_image(root / "2020" / "[Originals]" / "Sub" / "y.jpg", 2)
    make_image(root / "2021" / "[ORIGINALS]" / "Party" / "z.jpg", 3)
    make_image(root / "2020" / "Party" / "[Originals]" / "w.jpg", 4)
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    names = {
        r["name"]
        for r in await rows(
            engine, "SELECT t.name FROM tags t JOIN asset_tags a ON a.tag_id = t.id WHERE t.kind = 'event'"
        )
    }
    assert names == {"Party"}  # only from the folder that is not `[Originals]` itself
    assert await scalar(engine, "SELECT count(*) FROM tags WHERE lower(name) LIKE '%originals%'") == 0
    assert await scalar(engine, "SELECT count(*) FROM asset_tags") == 1


async def _move_out(engine, settings, user_id, name, dest):
    r = (await rows(engine, "SELECT id, revision FROM asset_files WHERE file_name = :n", n=name))[0]
    folder = await scalar(engine, "SELECT id FROM folders WHERE relative_path = :p", p=dest)
    res = await move_files(engine, settings, [MoveRequest(r["id"], r["revision"], folder)], requested_by=user_id)
    assert res[0].status == "done"


async def test_a_photo_that_becomes_visible_gets_the_jobs_it_missed(engine, settings, user_id):
    root = settings.library_root
    make_image(root / "2020" / "05" / "[Originals]" / "h.jpg", 1)
    make_image(root / "2020" / "05" / "[Originals]" / "h2.jpg", 2)
    make_image(root / "2020" / "05" / "vis.jpg", 3)
    make_image(root / "2020" / "06" / "z.jpg", 4)
    await scan_library(engine, settings, options=OPT)
    h = await asset_of(engine, "h.jpg")
    h2 = await asset_of(engine, "h2.jpg")
    vis = await asset_of(engine, "vis.jpg")
    async with engine.begin() as c:  # h and vis have previews; h2 has none yet
        await c.execute(text("UPDATE assets SET previews_at = now() WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": [h, vis]})
    assert await hidden_jobs(engine) == set()

    await _move_out(engine, settings, user_id, "vis.jpg", "2020/06")  # a visible photo: nothing new
    assert await hidden_jobs(engine, vis) == set()

    await _move_out(engine, settings, user_id, "h2.jpg", "2020/05")  # visible now, but no previews yet
    assert await hidden_jobs(engine, h2) == set()  # make_previews queues them when it finishes

    await _move_out(engine, settings, user_id, "h.jpg", "2020/05")
    assert await hidden_jobs(engine, h) == {"detect_faces", "embed_image", "describe_image"}
    keys = {r["dedupe_key"] for r in await rows(engine, "SELECT dedupe_key FROM jobs WHERE job_type = 'detect_faces'")}
    assert keys == {f"asset:{h}"}


async def test_suggestion_jobs_follow_a_photo_that_becomes_visible(engine, settings, user_id):
    root = settings.library_root
    make_image(root / "2020" / "05" / "[Originals]" / "h.jpg", 1)
    make_image(root / "2020" / "06" / "z.jpg", 4)
    await scan_library(engine, settings, options=OPT)
    h = await asset_of(engine, "h.jpg")
    async with engine.begin() as c:
        await c.execute(text("INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (:a, 'exif', '2020-05-17 14:00', 'minute')"), {"a": h})
    await _move_out(engine, settings, user_id, "h.jpg", "2020/06")
    assert await hidden_jobs(engine) == {"suggest_places"}  # no previews yet, so no AI jobs
    assert await scalar(engine, "SELECT dedupe_key FROM jobs WHERE job_type = 'suggest_places'") == "day:2020-05-17"
    assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = 'suggest_people'") == 0  # no faces


async def test_a_folder_renamed_outside_the_app_makes_its_photos_visible(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "05" / "[Originals]" / "h.jpg", 1)
    make_image(root / "2020" / "05" / "other.jpg", 2)
    await scan_library(engine, settings, options=OPT)
    h = await asset_of(engine, "h.jpg")
    async with engine.begin() as c:
        await c.execute(text("UPDATE assets SET previews_at = now() WHERE id = :i"), {"i": h})
    await scan_library(engine, settings, options=OPT)
    assert await hidden_jobs(engine) == set()
    os.rename(root / "2020" / "05" / "[Originals]", root / "2020" / "05" / "Old")
    s = await scan_library(engine, settings, options=OPT)
    assert s.files_moved == 1
    assert await hidden_jobs(engine, h) == {"detect_faces", "embed_image", "describe_image"}
    async with engine.connect() as c:
        assert not await is_hidden(c, h)


async def test_a_new_visible_copy_makes_a_hidden_photo_visible(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "05" / "[Originals]" / "h.jpg", 1)
    await scan_library(engine, settings, options=OPT)
    h = await asset_of(engine, "h.jpg")
    async with engine.begin() as c:
        await c.execute(text("UPDATE assets SET previews_at = now() WHERE id = :i"), {"i": h})
    make_image(root / "2020" / "05" / "copy.jpg", 1)  # the same photo, outside `[Originals]`
    await scan_library(engine, settings, options=OPT)
    assert await hidden_jobs(engine, h) == {"detect_faces", "embed_image", "describe_image"}


# ---------------------------------------------------------------- rule tags renamed by a person


async def test_renamed_event_tag_is_not_recreated(engine, settings, user_id):
    root = settings.library_root
    make_image(root / "2015" / "Eilat trip" / "a.jpg", 1)
    make_image(root / "2015" / "Eilat trip" / "b.jpg", 2)
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    async with engine.begin() as c:  # what `updateTag` does
        await c.execute(text("UPDATE tags SET name = 'Eilat 2015' WHERE name = 'Eilat trip'"))
    make_image(root / "2015" / "Eilat trip" / "c.jpg", 3)  # a new photo in the same folder
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    assert await scalar(engine, "SELECT count(*) FROM tags WHERE name = 'Eilat trip'") == 0
    got = {
        r["file_name"]: (r["name"], r["status"], r["source"])
        for r in await rows(
            engine,
            """SELECT f.file_name, t.name, at.status, at.source FROM asset_tags at JOIN tags t ON t.id = at.tag_id
               JOIN asset_files f ON f.asset_id = at.asset_id WHERE t.kind = 'event'""",
        )
    }
    assert got == {n: ("Eilat 2015", "auto", "rule") for n in ("a.jpg", "b.jpg", "c.jpg")}
    async with engine.begin() as c:  # and it stays that way
        assert [await derive_tags(c, r["id"]) for r in await rows(engine, "SELECT id FROM assets")] == [0, 0, 0]


async def _asset_with_date(engine, tag, when):
    async with engine.begin() as c:
        aid = (
            await c.execute(
                text("INSERT INTO assets (content_hash, byte_size, mime_type) VALUES (sha256(CAST(:t AS bytea)), 5, 'image/jpeg') RETURNING id"),
                {"t": tag.encode()},
            )
        ).scalar_one()
        await m.store_metadata(c, aid, m.Metadata(dates=[m.DateClaim("exif", when, "second")], readable=True))
        await derive_tags(c, aid)
    return aid


async def test_renamed_season_tag_is_not_recreated_for_new_photos(engine, settings):
    first = await _asset_with_date(engine, "one", datetime(2020, 7, 4, 14, 30))
    second = await _asset_with_date(engine, "two", datetime(2021, 7, 9, 15, 0))
    async with engine.begin() as c:
        await c.execute(text("UPDATE tags SET name = 'Sommer' WHERE name = 'Summer'"))
    third = await _asset_with_date(engine, "three", datetime(2022, 8, 1, 10, 0))
    winter = await _asset_with_date(engine, "winter", datetime(2022, 1, 1, 10, 0))
    assert await scalar(engine, "SELECT count(*) FROM tags WHERE name = 'Summer'") == 0
    async with engine.begin() as c:
        for a in (first, second):  # the earlier photos keep the renamed tag through a recompute
            assert await derive_tags(c, a) == 0
    names = lambda a: rows(  # noqa: E731
        engine, "SELECT t.name FROM asset_tags x JOIN tags t ON t.id = x.tag_id WHERE x.asset_id = :a ORDER BY 1", a=a
    )
    for a in (first, second, third):
        assert "Sommer" in [r["name"] for r in await names(a)]
    assert "Sommer" not in [r["name"] for r in await names(winter)]  # a winter photo is not summer
    assert "Winter" in [r["name"] for r in await names(winter)]


async def test_rule_tags_a_person_did_not_touch_still_follow_the_rules(engine, settings):
    a = await _asset_with_date(engine, "one", datetime(2020, 7, 4, 14, 30))
    async with engine.begin() as c:
        await c.execute(text("UPDATE asset_dates SET taken_at = '2020-01-04 22:00' WHERE asset_id = :a"), {"a": a})
        await derive_tags(c, a)
    got = [r["name"] for r in await rows(engine, "SELECT t.name FROM asset_tags x JOIN tags t ON t.id = x.tag_id WHERE x.asset_id = :a ORDER BY 1", a=a)]
    assert got == ["Night", "Winter"]
