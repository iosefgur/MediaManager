# ruff: noqa: E501
"""Source scope (migration 0021, docs/architecture.md "Sources", Scope): files outside a source's scope
are not read and are hidden, never missing and never deleted. Year folders may be `YYYY` or
`YYYY-YYYY`. Every library is a throwaway folder with synthetic images.
"""

from __future__ import annotations

import os
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.sync import event_tags, metadata, visibility
from backend.sync.folderops import FolderRefused, create_folder
from backend.sync.library import load_source
from backend.sync.paths import is_range_name, scope_year, year_folder, year_index
from backend.sync.scanner import ScanOptions, scan_library
from backend.sync.watcher import SourceWatcher

from .conftest import add_source, first_source_id, make_image, rows, scalar

pytestmark = pytest.mark.asyncio
OPT = ScanOptions(quiet_seconds=0)
NOW = datetime(2026, 12, 27)


async def scan(engine, settings, source_id=None, **kw):
    kw.setdefault("options", OPT)
    return await scan_library(engine, settings, source_id=source_id, **kw)


async def paths(engine, source_id):
    return sorted(
        (r["relative_path"], r["status"])
        for r in await rows(
            engine, "SELECT relative_path, status FROM asset_files WHERE source_id = :s", s=source_id
        )
    )


async def visible_paths(engine, source_id):
    return sorted(
        r["relative_path"]
        for r in await rows(
            engine,
            f"SELECT f.relative_path FROM asset_files f WHERE f.source_id = :s AND f.status = 'present' AND {visibility.visible_file_sql('f')}",  # noqa: S608
            s=source_id,
        )
    )


async def set_scope(engine, source_id, scope, first_year):
    async with engine.begin() as c:
        await c.execute(
            text("UPDATE sources SET scope = :s, first_year = :y WHERE id = :i"), {"s": scope, "y": first_year, "i": source_id}
        )


async def snapshot(engine):
    return {
        "files": [tuple(r.values()) for r in await rows(engine, "SELECT id, asset_id, source_id, relative_path, status, last_scan_id FROM asset_files ORDER BY id")],
        "assets": await scalar(engine, "SELECT count(*) FROM assets"),
        "folders": [tuple(r.values()) for r in await rows(engine, "SELECT id, relative_path, in_scope FROM folders ORDER BY id")],
        "jobs": await scalar(engine, "SELECT count(*) FROM jobs"),
    }


def build(root):
    """A library with year folders, range folders, other folders and a file at the root (seed = file)."""
    make_image(root / "2015" / "07" / "a.jpg", 1)
    make_image(root / "2002-2003" / "Birthday" / "b.jpg", 2)
    make_image(root / "1996-1998" / "c.jpg", 3)
    make_image(root / "1996" / "d.jpg", 4)
    make_image(root / "2003-2002" / "e.jpg", 5)  # a range backwards is not a year folder
    make_image(root / "Family" / "Trip" / "f.jpg", 6)
    make_image(root / "2015 trip" / "g.jpg", 7)
    make_image(root / "root.jpg", 8)


# ---------------------------------------------------------------- the rule on names


async def test_scope_year_mirrors_the_database_rule():
    assert scope_year("2015") == 2015 and scope_year("0999") == 999
    assert scope_year("2002-2003") == 2002 and scope_year("2002-2002") == 2002 and scope_year("1999-2010") == 1999
    for bad in ["2003-2002", "Family", "", "201", "20150", "2002 - 2003", "2002-03", "2002-2003-2004", "2015 trip", " 2015", "2002_2003", "２０１５", "٢٠١٥", "2015\n"]:
        assert scope_year(bad) is None, bad
    assert year_folder("2002-2003", 1997) and not year_folder("1996-1998", 1997) and not year_folder("Family", 1997)
    assert year_folder("1997", 1997) and not year_folder("1996", 1997) and year_folder("2099", 1997, None)
    assert is_range_name("2002-2003") and not is_range_name("2002") and not is_range_name("2003-2002")


async def test_scope_year_gives_what_the_database_gives(engine):
    names = ["2015", "0999", "2002-2003", "2002-2002", "1999-2010", "2003-2002", "Family", "", "201", "20150", "2002 - 2003", "2002-03", "2002-2003-2004", "2015 trip", " 2015", "２０１５", "٢٠١٥", "2015\n"]
    for n in names:
        assert scope_year(n) == await scalar(engine, "SELECT mm_scope_year(:n)", n=n), repr(n)


# ---------------------------------------------------------------- dates and events below a range folder


async def test_a_range_folder_is_the_year_level_but_gives_no_year():
    assert year_index(["2002-2003", "Birthday"]) == 0 and year_index(["Family", "2015"]) == 1
    assert year_index(["Family", "2003-2002"]) is None
    assert metadata.folder_year_of("2002-2003/Birthday/b.jpg") is None
    assert metadata.folder_year_of("2015/07/a.jpg") == 2015
    assert metadata.folder_year_of("Family/2015/07/a.jpg") == 2015
    # No month or day is read below a range, and a date in a folder name still counts.
    assert metadata.date_from_folders("2002-2003/07/12/b.jpg", NOW) is None
    assert metadata.date_from_folders("2002-2003/2003-05-17 Party/b.jpg", NOW) == (datetime(2003, 5, 17), "day")
    assert metadata.date_from_folders("2015/07/12/a.jpg", NOW) == (datetime(2015, 7, 12), "day")


async def test_the_event_rule_starts_below_a_range_folder():
    assert event_tags.event_name_for_path("2002-2003/Birthday/b.jpg") == "Birthday"
    assert event_tags.event_name_for_path("2002-2003/07/Birthday/b.jpg") == "Birthday"
    assert event_tags.event_name_for_path("2002-2003/b.jpg") is None
    assert event_tags.event_name_for_path("Family/2002-2003/Birthday/b.jpg") == "Birthday"


# ---------------------------------------------------------------- scans


async def test_a_year_folders_source_reads_years_and_ranges_only_and_a_second_scan_changes_nothing(engine, settings):
    build(settings.library_root)
    r = await scan(engine, settings)
    assert (r.status, r.files_added, r.files_missing) == ("completed", 2, 0)
    sid = await first_source_id(engine)
    # 1996-1998 and 1996 start before the first year, 2003-2002 is no range, the rest are no years.
    assert await paths(engine, sid) == [("2002-2003/Birthday/b.jpg", "present"), ("2015/07/a.jpg", "present")]
    before = await snapshot(engine)
    r2 = await scan(engine, settings)
    assert (r2.files_added, r2.files_changed, r2.files_moved, r2.files_missing, r2.files_failed) == (0, 0, 0, 0, 0)
    after = await snapshot(engine)
    after["files"] = [f[:5] for f in after["files"]]
    before["files"] = [f[:5] for f in before["files"]]
    assert after == before
    # No folder of the out-of-scope tree was made, and the root (shown) holds no files.
    names = {r["relative_path"] for r in await rows(engine, "SELECT relative_path FROM folders")}
    assert not any(n.startswith(("Family", "1996", "2003-2002", "2015 trip")) for n in names), names
    assert (settings.library_root / "root.jpg").exists()


async def test_exact_files_of_a_year_folders_source(engine, settings):
    build(settings.library_root)
    await scan(engine, settings)
    sid = await first_source_id(engine)
    assert await paths(engine, sid) == [("2002-2003/Birthday/b.jpg", "present"), ("2015/07/a.jpg", "present")]
    assert await visible_paths(engine, sid) == ["2002-2003/Birthday/b.jpg", "2015/07/a.jpg"]


async def test_widening_the_scope_shows_what_is_known_and_the_next_scan_reads_the_rest(engine, settings):
    build(settings.library_root)
    await scan(engine, settings)
    sid = await first_source_id(engine)
    await set_scope(engine, sid, "year_folders", 1996)
    r = await scan(engine, settings)
    assert (r.files_added, r.files_missing) == (2, 0)  # 1996-1998/c.jpg and 1996/d.jpg
    assert await visible_paths(engine, sid) == ["1996-1998/c.jpg", "1996/d.jpg", "2002-2003/Birthday/b.jpg", "2015/07/a.jpg"]
    await set_scope(engine, sid, "everything", None)
    r = await scan(engine, settings)
    assert (r.files_added, r.files_missing) == (4, 0)  # 2003-2002, Family, 2015 trip, and the file at the root
    assert await scalar(engine, "SELECT count(*) FROM asset_files WHERE source_id = :s AND status = 'present'", s=sid) == 8
    assert await visible_paths(engine, sid) == sorted(
        ["1996-1998/c.jpg", "1996/d.jpg", "2002-2003/Birthday/b.jpg", "2003-2002/e.jpg", "2015 trip/g.jpg", "2015/07/a.jpg", "Family/Trip/f.jpg", "root.jpg"]
    )


async def test_narrowing_the_scope_hides_files_and_a_scan_neither_reads_nor_loses_them(engine, settings):
    build(settings.library_root)
    sid = await first_source_id(engine)
    await set_scope(engine, sid, "everything", None)
    r = await scan(engine, settings)
    assert r.files_added == 8
    async with engine.begin() as c:
        await c.execute(text("UPDATE assets SET previews_at = now()"))
    jobs_before = await scalar(engine, "SELECT count(*) FROM jobs")
    await set_scope(engine, sid, "year_folders", 2010)
    assert await visible_paths(engine, sid) == ["2015/07/a.jpg"]
    # Their files vanish from disk while they are hidden: still not missing, nothing decided.
    os.remove(settings.library_root / "Family" / "Trip" / "f.jpg")
    os.remove(settings.library_root / "2002-2003" / "Birthday" / "b.jpg")
    r = await scan(engine, settings)
    assert (r.status, r.files_added, r.files_moved, r.files_missing, r.files_failed) == ("completed", 0, 0, 0, 0)
    assert await scalar(engine, "SELECT count(*) FROM asset_files WHERE status = 'missing'") == 0
    assert await scalar(engine, "SELECT count(*) FROM asset_files") == 8
    assert await scalar(engine, "SELECT count(*) FROM jobs") == jobs_before
    async with engine.connect() as c:
        hidden = {
            r["relative_path"]: await visibility.is_hidden(c, r["asset_id"])
            for r in (await c.execute(text("SELECT relative_path, asset_id FROM asset_files"))).mappings().all()
        }
    assert {p for p, h in hidden.items() if not h} == {"2015/07/a.jpg"} and len(hidden) == 8
    # Widened again, the scan decides about them: the two removed files are now missing.
    await set_scope(engine, sid, "everything", None)
    r = await scan(engine, settings)
    assert (r.files_added, r.files_missing) == (0, 2)
    assert sorted(p for p, s in await paths(engine, sid) if s == "missing") == ["2002-2003/Birthday/b.jpg", "Family/Trip/f.jpg"]


async def test_a_photo_with_a_copy_in_scope_is_visible_and_one_without_is_hidden(engine, settings):
    root = settings.library_root
    make_image(root / "Family" / "both.jpg", 1)
    make_image(root / "2015" / "both-copy.jpg", 1)  # the same photo
    make_image(root / "Family" / "only.jpg", 2)
    sid = await first_source_id(engine)
    await set_scope(engine, sid, "everything", None)
    await scan(engine, settings)
    assert await scalar(engine, "SELECT count(*) FROM assets") == 2
    await set_scope(engine, sid, "year_folders", 1997)
    async with engine.connect() as c:
        by = {
            r["file_name"]: await visibility.is_hidden(c, r["asset_id"])
            for r in (await c.execute(text("SELECT file_name, asset_id FROM asset_files"))).mappings().all()
        }
    assert by == {"both.jpg": False, "both-copy.jpg": False, "only.jpg": True}
    assert await visible_paths(engine, sid) == ["2015/both-copy.jpg"]


async def test_a_folder_scan_of_an_out_of_scope_folder_reads_and_decides_nothing(engine, settings):
    root = settings.library_root
    make_image(root / "Family" / "f.jpg", 1)
    make_image(root / "2015" / "a.jpg", 2)
    sid = await first_source_id(engine)
    await set_scope(engine, sid, "everything", None)
    await scan(engine, settings)
    await set_scope(engine, sid, "year_folders", 1997)
    os.remove(root / "Family" / "f.jpg")
    make_image(root / "Family" / "new.jpg", 3)
    runs = await scalar(engine, "SELECT count(*) FROM scan_runs")
    r = await scan(engine, settings, folder_path="Family")
    assert (r.status, r.files_seen, r.files_added, r.files_missing) == ("completed", 0, 0, 0)
    assert await scalar(engine, "SELECT count(*) FROM scan_runs") == runs  # nothing started
    assert await scalar(engine, "SELECT count(*) FROM assets") == 2
    assert ("Family/f.jpg", "present") in await paths(engine, sid)
    # A folder scan of a folder in scope still decides about its own files.
    os.remove(root / "2015" / "a.jpg")
    r = await scan(engine, settings, folder_path="2015")
    assert r.files_missing == 1


async def test_a_whole_scan_of_a_range_folder_resumes_after_a_crash_and_adds_nothing_twice(engine, settings):
    root = settings.library_root
    for i in range(3):
        make_image(root / "2002-2003" / f"d{i}" / "a.jpg", 10 + i)
    make_image(root / "Family" / "x.jpg", 99)
    boom = {"n": 0}

    async def crash(rel):
        boom["n"] += 1
        if boom["n"] == 3:
            raise RuntimeError("crash")

    with pytest.raises(RuntimeError):
        await scan(engine, settings, options=ScanOptions(quiet_seconds=0, on_directory_done=crash))
    r = await scan(engine, settings)
    assert r.status == "completed"
    sid = await first_source_id(engine)
    assert [p for p, _ in await paths(engine, sid)] == ["2002-2003/d0/a.jpg", "2002-2003/d1/a.jpg", "2002-2003/d2/a.jpg"]
    assert await scalar(engine, "SELECT count(*) FROM assets") == 3


async def test_a_file_moved_out_of_scope_on_disk_is_missing_where_it_was_and_not_read_where_it_is(engine, settings):
    root = settings.library_root
    make_image(root / "2015" / "a.jpg", 1)
    make_image(root / "2015" / "keep.jpg", 2)  # something is still read, so this is no outage
    await scan(engine, settings)
    (root / "Family").mkdir()
    os.replace(root / "2015" / "a.jpg", root / "Family" / "a.jpg")
    r = await scan(engine, settings)
    assert (r.files_added, r.files_moved, r.files_missing) == (0, 0, 1)
    sid = await first_source_id(engine)
    assert await paths(engine, sid) == [("2015/a.jpg", "missing"), ("2015/keep.jpg", "present")]
    assert await scalar(engine, "SELECT count(*) FROM assets") == 2  # the photo keeps its record


async def test_an_unreachable_year_folders_source_is_an_outage_and_marks_nothing(engine, settings):
    root = settings.library_root
    make_image(root / "2015" / "a.jpg", 1)
    make_image(root / "2002-2003" / "b.jpg", 2)
    await scan(engine, settings)
    os.remove(root / "2015" / "a.jpg")
    os.remove(root / "2002-2003" / "b.jpg")
    os.rmdir(root / "2015")
    os.rmdir(root / "2002-2003")
    r = await scan(engine, settings)
    assert r.status == "failed" and r.error == "library_unavailable"
    assert await scalar(engine, "SELECT count(*) FROM asset_files WHERE status = 'missing'") == 0


# ---------------------------------------------------------------- watcher


async def test_the_watcher_follows_the_same_rule(engine, settings):
    async with engine.connect() as c:
        source = await load_source(c, await first_source_id(engine))
    w = SourceWatcher(engine, settings, source, debounce_seconds=5)
    assert w._in_scope("2002-2003/Birthday/b.jpg") and w._in_scope("2015/a.jpg")
    assert not w._in_scope("1996-1998/c.jpg") and not w._in_scope("2003-2002/e.jpg") and not w._in_scope("Family/f.jpg")
    w.feed("1996-1998/c.jpg", is_directory=False, now=0)
    w.feed("2002-2003/b.jpg", is_directory=False, now=0)
    assert sorted(w._pending) == ["2002-2003"]


# ---------------------------------------------------------------- folders


async def test_a_folder_cannot_be_made_below_a_folder_out_of_scope(engine, settings, user_id, tmp_path):
    other = tmp_path / "other"
    make_image(other / "2015" / "a.jpg", 1)
    make_image(other / "Family" / "f.jpg", 2)
    sid = await add_source(engine, other)
    await scan(engine, settings, sid)
    await set_scope(engine, sid, "year_folders", 1997)

    async def fid(path):
        return await scalar(engine, "SELECT id FROM folders WHERE source_id = :s AND relative_path = :p", s=sid, p=path)

    assert await scalar(engine, "SELECT in_scope FROM folders WHERE id = :i", i=await fid("Family")) is False
    with pytest.raises(FolderRefused):
        await create_folder(engine, settings, parent_id=await fid("Family"), name="New", requested_by=user_id)
    assert not (other / "Family" / "New").exists()
    res = await create_folder(engine, settings, parent_id=await fid("2015"), name="New", requested_by=user_id)
    assert res.status == "done" and (other / "2015" / "New").is_dir()
