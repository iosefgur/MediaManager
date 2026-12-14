# ruff: noqa: E501
from __future__ import annotations

import os
import shutil
import unicodedata

import pytest
from sqlalchemy import text

from backend.sync.event_tags import event_name_for_path, event_name_of_folder
from backend.sync.scanner import ScanOptions, scan_library
from backend.sync.tags import derive_tags

from .conftest import make_image, rows, scalar

HE = "\u05d8\u05d9\u05d5\u05dc \u05d1\u05d0\u05d9\u05dc\u05ea"  # a Hebrew trip name
RLM, LRM = "\u200f", "\u200e"


@pytest.mark.parametrize(
    ("folder", "expected"),
    [
        ("Eilat trip", "Eilat trip"),
        ("2015-07-12 Eilat trip", "Eilat trip"),
        ("2015.07.12 - Eilat trip", "Eilat trip"),
        ("2015_07_12_Eilat trip", "Eilat trip"),
        ("20150712 Eilat trip", "Eilat trip"),
        ("20150712_Eilat trip", "Eilat trip"),
        ("12.07.2015 Eilat trip", "Eilat trip"),
        ("12-07-2015 - Eilat trip", "Eilat trip"),
        ("12.07.15 Eilat trip", "Eilat trip"),
        ("2015-07 Eilat trip", "Eilat trip"),
        ("2015 Eilat trip", "Eilat trip"),
        ("2015-07-12 - 2015-07-14 Eilat trip", "Eilat trip"),
        ("Eilat trip 2015-07-12", "Eilat trip 2015-07-12"),  # only a leading date is removed
        ("10 days in Rome", "10 days in Rome"),  # not a date
        ("1000 photos", "1000 photos"),
        ("  Eilat   trip  ", "Eilat trip"),
        (HE, HE),
        (f"2015-07-12 {HE}", HE),
        (f"{RLM}2015-07-12{RLM} {HE}{LRM}", HE),  # direction marks around dates and names
        (f"{RLM}{HE}", HE),
        # Nothing to say:
        ("05", None),
        ("2015", None),
        ("2015-07", None),
        ("2015-07-12", None),
        ("12.07.2015", None),
        ("20150712", None),
        ("2015-07-12 - 2015-07-14", None),
        ("[Originals]", None),
        ("[originals]", None),
        ("DCIM", None),
        ("100CANON", None),
        ("101NIKON", None),
        ("100_FUJI", None),
        ("100MSDCF", None),
        ("100APPLE", None),
        ("MISC", None),
        ("IMG_1234", None),
        ("New folder", None),
        ("New folder (2)", None),
        ("(3)", None),
        ("", None),
    ],
)
def test_folder_names(folder, expected):
    assert event_name_of_folder(folder) == expected


def test_unicode_forms_give_one_name():
    nfd = unicodedata.normalize("NFD", "Caf\u00e9 night")
    assert event_name_of_folder(nfd) == unicodedata.normalize("NFC", nfd)
    assert event_name_of_folder("2020-01-01 " + nfd) == "Caf\u00e9 night"


def test_month_folders_directly_under_the_year_say_nothing():
    assert event_name_of_folder("05 - May", directly_under_year=True) is None
    assert event_name_of_folder("May", directly_under_year=True) is None
    assert event_name_of_folder("\u05de\u05d0\u05d9", directly_under_year=True) is None  # Hebrew "May"
    assert event_name_of_folder("05 \u05de\u05d0\u05d9", directly_under_year=True) is None
    assert event_name_of_folder("May", directly_under_year=False) == "May"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("2015/Eilat/a.jpg", "Eilat"),
        ("2015/07/Eilat/a.jpg", "Eilat"),
        ("2015/07/12/a.jpg", None),
        ("2015/07/12/Eilat/a.jpg", "Eilat"),
        ("2015/2015-07-12 Eilat/sub/deeper/a.jpg", "Eilat"),
        ("2015/2015-07-12 Eilat/[Originals]/a.jpg", "Eilat"),
        ("2015/07/DCIM/100CANON/a.jpg", None),
        ("2015/07/Eilat/100CANON/a.jpg", "Eilat"),
        ("2015/a.jpg", None),
        ("2015/05/a.jpg", None),
        ("2015/[Originals]/a.jpg", None),
        (f"2015/{HE}/a.jpg", HE),
        ("2015/07/12 Eilat/a.jpg", "Eilat"),  # directly under a month: the day number is dropped
        ("2015/07/12-Eilat/a.jpg", "Eilat"),
        ("2015/07/31_Eilat/a.jpg", "Eilat"),
        ("2015/07/12.07.2015 Eilat/a.jpg", "Eilat"),
        ("2015/07/32 Eilat/a.jpg", "32 Eilat"),  # not a day
        ("2015/07/12/12 Eilat/a.jpg", "12 Eilat"),  # only directly under a month folder
        ("2015/May/12 Eilat/a.jpg", "Eilat"),
        ("2015/10 days in Rome/a.jpg", "10 days in Rome"),  # directly under a year: kept
        ("2015/12 Eilat/a.jpg", "12 Eilat"),
        ("2015/07/12/Eilat/a.jpg", "Eilat"),
    ],
)
def test_paths(path, expected):
    assert event_name_for_path(path) == expected


# ---------------------------------------------------------------- with the database

pytestmark_db = pytest.mark.asyncio
OPT = ScanOptions(quiet_seconds=0)


async def derive_all(engine):
    ids = [r["id"] for r in await rows(engine, "SELECT id FROM assets ORDER BY id")]
    async with engine.begin() as c:
        for i in ids:
            await derive_tags(c, i)


async def event_tags(engine, file_name):
    return [
        (r["name"], r["status"], r["source"])
        for r in await rows(
            engine,
            """SELECT t.name, a.status, a.source FROM asset_tags a JOIN tags t ON t.id = a.tag_id
               JOIN asset_files f ON f.asset_id = a.asset_id
               WHERE f.file_name = :n AND t.kind = 'event' ORDER BY t.name""",
            n=file_name,
        )
    ]


@pytest.mark.asyncio
async def test_event_tags_applied_to_folder_and_subfolders(engine, settings):
    root = settings.library_root
    make_image(root / "2015" / "2015-07-12 Eilat trip" / "a.jpg", 1)
    make_image(root / "2015" / "2015-07-12 Eilat trip" / "sub" / "b.jpg", 2)
    make_image(root / "2015" / "2015-07-12 Eilat trip" / "[Originals]" / "c.jpg", 3)
    make_image(root / "2015" / "07" / "d.jpg", 4)
    make_image(root / "2015" / "07" / "100CANON" / "e.jpg", 5)
    make_image(root / "2015" / HE / "f.jpg", 6)
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    for name in ("a.jpg", "b.jpg", "c.jpg"):
        assert await event_tags(engine, name) == [("Eilat trip", "auto", "rule")]
    assert await event_tags(engine, "d.jpg") == [] and await event_tags(engine, "e.jpg") == []
    assert await event_tags(engine, "f.jpg") == [(HE, "auto", "rule")]
    kinds = {r["kind"] for r in await rows(engine, "SELECT kind FROM tags WHERE name = 'Eilat trip'")}
    assert kinds == {"event"}
    async with engine.begin() as c:  # idempotent
        n = [await derive_tags(c, r["id"]) for r in await rows(engine, "SELECT id FROM assets")]
    assert sum(n) == 0


@pytest.mark.asyncio
async def test_hebrew_forms_and_marks_share_one_tag(engine, settings):
    root = settings.library_root
    marked = f"{RLM}{HE}{LRM}"
    nfd = unicodedata.normalize("NFD", "Caf\u00e9 party")
    make_image(root / "2015" / marked / "a.jpg", 1)
    make_image(root / "2015" / ("2015-07-01 " + HE) / "b.jpg", 2)
    make_image(root / "2016" / nfd / "c.jpg", 3)
    make_image(root / "2017" / "Caf\u00e9 party" / "d.jpg", 4)
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    assert await event_tags(engine, "a.jpg") == await event_tags(engine, "b.jpg") == [(HE, "auto", "rule")]
    assert await scalar(engine, "SELECT count(*) FROM tags WHERE kind = 'event'") == 2
    assert await event_tags(engine, "c.jpg") == await event_tags(engine, "d.jpg")


@pytest.mark.asyncio
async def test_rejected_event_tag_survives_rescan_and_recompute(engine, settings, user_id):
    root = settings.library_root
    make_image(root / "2015" / "Eilat trip" / "a.jpg", 1)
    make_image(root / "2015" / "Eilat trip" / "b.jpg", 2)
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    async with engine.begin() as c:
        await c.execute(
            text(
                """UPDATE asset_tags SET status = 'rejected', decided_by = :u, decided_at = clock_timestamp()
                   WHERE asset_id = (SELECT asset_id FROM asset_files WHERE file_name = 'a.jpg')"""
            ),
            {"u": user_id},
        )
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    assert await event_tags(engine, "a.jpg") == [("Eilat trip", "rejected", "rule")]
    assert await event_tags(engine, "b.jpg") == [("Eilat trip", "auto", "rule")]
    # The photo moves to another event: the decision stays, the new event is added, nothing else is removed.
    (root / "2015" / "Haifa").mkdir()
    shutil.move(root / "2015" / "Eilat trip" / "a.jpg", root / "2015" / "Haifa" / "a.jpg")
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    assert await event_tags(engine, "a.jpg") == [
        ("Eilat trip", "rejected", "rule"),
        ("Haifa", "auto", "rule"),
    ]


@pytest.mark.asyncio
async def test_moving_a_photo_recomputes_its_event(engine, settings):
    root = settings.library_root
    make_image(root / "2015" / "Eilat trip" / "a.jpg", 1)
    make_image(root / "2015" / "Haifa" / "z.jpg", 2)
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    shutil.move(root / "2015" / "Eilat trip" / "a.jpg", root / "2015" / "Haifa" / "a.jpg")
    s = await scan_library(engine, settings, options=OPT)
    assert s.files_moved == 1
    # The scan queued the recomputation itself.
    assert (
        await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = 'derive_tags' AND status = 'queued'")
        >= 1
    )
    await derive_all(engine)
    assert await event_tags(engine, "a.jpg") == [("Haifa", "auto", "rule")]  # the old rule row is gone


@pytest.mark.asyncio
async def test_move_files_job_queues_derive_tags(engine, settings, user_id):
    from backend.sync.moves import MoveRequest, move_files

    root = settings.library_root
    make_image(root / "2015" / "Eilat trip" / "a.jpg", 1)
    make_image(root / "2015" / "Haifa" / "z.jpg", 2)
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    async with engine.begin() as c:
        await c.execute(text("DELETE FROM jobs"))
    f = (await rows(engine, "SELECT id, revision FROM asset_files WHERE file_name = 'a.jpg'"))[0]
    dest = await scalar(engine, "SELECT id FROM folders WHERE relative_path = '2015/Haifa'")
    (r,) = await move_files(
        engine, settings, [MoveRequest(f["id"], f["revision"], dest)], requested_by=user_id
    )
    assert r.status == "done"
    assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = 'derive_tags'") == 1
    await derive_all(engine)
    assert await event_tags(engine, "a.jpg") == [("Haifa", "auto", "rule")]


@pytest.mark.asyncio
async def test_copy_in_another_event_adds_it_and_removing_it_removes_it(engine, settings):
    root = settings.library_root
    make_image(root / "2015" / "Eilat trip" / "a.jpg", 1)
    await scan_library(engine, settings, options=OPT)
    (root / "2015" / "Best of").mkdir()
    shutil.copy2(root / "2015" / "Eilat trip" / "a.jpg", root / "2015" / "Best of" / "a_copy.jpg")
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    assert [t[0] for t in await event_tags(engine, "a.jpg")] == ["Best of", "Eilat trip"]
    os.remove(root / "2015" / "Best of" / "a_copy.jpg")
    await scan_library(engine, settings, options=OPT)  # the copy is now missing
    await derive_all(engine)
    assert [t[0] for t in await event_tags(engine, "a.jpg")] == ["Eilat trip"]


@pytest.mark.asyncio
async def test_other_sources_and_confirmed_tags_are_not_touched(engine, settings, user_id):
    root = settings.library_root
    make_image(root / "2015" / "Eilat trip" / "a.jpg", 1)
    await scan_library(engine, settings, options=OPT)
    aid = await scalar(engine, "SELECT id FROM assets")
    async with engine.begin() as c:
        await c.execute(text("INSERT INTO tags (name, kind) VALUES ('Beach', 'general'), ('Haifa', 'event')"))
        await c.execute(
            text(
                """INSERT INTO asset_tags (asset_id, tag_id, source, status, decided_by, decided_at)
                   SELECT :a, id, 'human', 'confirmed', :u, now() FROM tags WHERE name = 'Haifa'"""
            ),
            {"a": aid, "u": user_id},
        )
        await derive_tags(c, aid)
    assert await event_tags(engine, "a.jpg") == [
        ("Eilat trip", "auto", "rule"),
        ("Haifa", "confirmed", "human"),
    ]


@pytest.mark.asyncio
async def test_report_counts_event_tags(engine, settings):
    from backend.sync import report

    root = settings.library_root
    make_image(root / "2015" / "Eilat trip" / "a.jpg", 1)
    make_image(root / "2015" / "Eilat trip" / "b.jpg", 2)
    make_image(root / "2015" / "05" / "c.jpg", 3)
    await scan_library(engine, settings, options=OPT)
    await derive_all(engine)
    out = await report.build(engine, settings)
    assert out["event_tags"] == {
        "tags_created": 1,
        "assets_with_event_tag": 2,
        "rule_rows_rejected_by_people": 0,
    }
    assert "Eilat" not in str(out)
