# ruff: noqa: E501
"""Several source folders (docs/architecture.md "Sources"): scans, rules, resolver, moves, jobs.

Every library here is a throwaway folder with synthetic images.
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.sync import event_tags, metadata, moves, visibility
from backend.sync.library import (
    PathOutsideLibrary,
    SourceInfo,
    load_source,
    open_file,
    resolve_in,
    sidecar_path,
    view_for,
)
from backend.sync.moves import MoveRequest, move_files, recover_pending
from backend.sync.scanner import ScanOptions, SourceNotScannable, scan_library

from .conftest import add_source, first_source_id, make_image, rows, scalar
from .test_library_tags_handlers import _link

pytestmark = pytest.mark.asyncio
OPT = ScanOptions(quiet_seconds=0)


async def scan(engine, settings, source_id=None, **kw):
    kw.setdefault("options", OPT)
    return await scan_library(engine, settings, source_id=source_id, **kw)


async def files(engine, source_id=None):
    where = "WHERE source_id = :s" if source_id else ""
    return await rows(
        engine,
        f"SELECT id, asset_id, source_id, relative_path, status FROM asset_files {where} ORDER BY source_id, relative_path",  # noqa: S608
        **({"s": source_id} if source_id else {}),
    )


@pytest.fixture
def other_root(tmp_path):
    p = tmp_path / "other"
    p.mkdir()
    return p


# ---------------------------------------------------------------- scans


async def test_each_source_has_its_own_tree_scope_and_rows(engine, settings, other_root):
    lib = settings.library_root
    make_image(lib / "2020" / "05" / "a.jpg", 1)
    make_image(lib / "Misc" / "skipped.jpg", 2)  # the year rule of the first source
    make_image(other_root / "loose.jpg", 3)  # directly in the folder: included in an everything source
    make_image(other_root / "Trips" / "2019" / "b.jpg", 4)
    make_image(other_root / "1950" / "old.jpg", 5)  # no year rule here
    (other_root / "@eaDir").mkdir()
    make_image(other_root / "@eaDir" / "thumb.jpg", 6)  # housekeeping folders are skipped at every level
    sid = await add_source(engine, other_root, name="Other")
    first = await first_source_id(engine)

    s1 = await scan(engine, settings, first)
    s2 = await scan(engine, settings, sid)
    assert (s1.status, s1.source_id, s1.files_added) == ("completed", first, 1)
    assert (s2.status, s2.source_id, s2.files_added) == ("completed", sid, 3)
    assert sorted((f["source_id"], f["relative_path"]) for f in await files(engine)) == [
        (first, "2020/05/a.jpg"),
        (sid, "1950/old.jpg"),
        (sid, "Trips/2019/b.jpg"),
        (sid, "loose.jpg"),
    ]
    # One root folder per source; every folder row is in the source of its files.
    roots = await rows(engine, "SELECT source_id FROM folders WHERE parent_id IS NULL ORDER BY source_id")
    assert [r["source_id"] for r in roots] == [first, sid]
    assert await scalar(engine, "SELECT count(*) FROM folders f JOIN asset_files x ON x.folder_id = f.id WHERE x.source_id <> f.source_id") == 0
    assert await scalar(engine, "SELECT source_id FROM scan_runs WHERE id = :i", i=s2.run_id) == sid


async def test_a_second_scan_of_unchanged_sources_changes_nothing(engine, settings, other_root):
    make_image(settings.library_root / "2020" / "a.jpg", 1)
    make_image(other_root / "x" / "b.jpg", 2)
    make_image(other_root / "c.jpg", 3)
    sid = await add_source(engine, other_root)
    first = await first_source_id(engine)
    for s in (first, sid):
        await scan(engine, settings, s)

    async def snapshot():
        return (
            await rows(engine, "SELECT id, asset_id, source_id, relative_path, mtime_ns, status, revision FROM asset_files ORDER BY id"),
            await rows(engine, "SELECT id, content_hash, revision FROM assets ORDER BY id"),
            await rows(engine, "SELECT id, source_id, relative_path FROM folders ORDER BY id"),
            await scalar(engine, "SELECT count(*) FROM jobs"),
        )

    snap = await snapshot()
    for s in (first, sid):
        r = await scan(engine, settings, s)
        assert (r.files_added, r.files_changed, r.files_moved, r.files_missing) == (0, 0, 0, 0)
    assert await snapshot() == snap


async def test_same_path_in_two_sources_is_two_files_and_same_content_is_one_photo(engine, settings, other_root):
    lib = settings.library_root
    make_image(lib / "2020" / "same.jpg", 1)
    make_image(lib / "2020" / "own.jpg", 2)
    make_image(other_root / "2020" / "same.jpg", 3)  # same relative path, other content
    make_image(other_root / "2020" / "copy.jpg", 1)  # same content as the library file
    sid = await add_source(engine, other_root)
    first = await first_source_id(engine)
    await scan(engine, settings, first)
    r = await scan(engine, settings, sid)
    assert (r.files_added, r.files_moved, r.files_missing) == (2, 0, 0)  # a copy, never a move
    assert r.extra["new_assets"] == 1 and r.extra["duplicates"] == 1
    assert await scalar(engine, "SELECT count(*) FROM assets") == 3
    # The new copy is a second file of the photo that exists already; it was recorded as added only once.
    rec = await rows(engine, "SELECT scan_run_id, kind FROM scan_assets ORDER BY asset_id")
    assert sorted(x["scan_run_id"] for x in rec) == sorted([1, 1, r.run_id])
    f = await files(engine)
    assert all(x["status"] == "present" for x in f) and len(f) == 4


async def test_moves_are_recognised_only_within_a_source(engine, settings, other_root):
    lib = settings.library_root
    make_image(lib / "2020" / "a.jpg", 1)
    make_image(lib / "2020" / "stays.jpg", 7)  # a scan that sees nothing at all is an outage, not a deletion
    sid = await add_source(engine, other_root)
    first = await first_source_id(engine)
    await scan(engine, settings, first)
    # The photo's file is moved by another program into the other source.
    shutil.move(str(lib / "2020" / "a.jpg"), str(other_root / "a.jpg"))
    r = await scan(engine, settings, sid)
    assert (r.files_added, r.files_moved) == (1, 0)  # a copy found, not a move out of the first source
    assert {f["status"] for f in await files(engine, first)} == {"present"}
    r = await scan(engine, settings, first)
    assert (r.files_moved, r.files_missing) == (0, 1)  # the file left its source: missing there
    assert await scalar(engine, "SELECT count(*) FROM assets") == 2
    assert await scalar(engine, "SELECT count(*) FROM asset_files WHERE status = 'present'") == 2
    # A move inside one source is a move.
    os.makedirs(other_root / "sub")
    shutil.move(str(other_root / "a.jpg"), str(other_root / "sub" / "b.jpg"))
    r = await scan(engine, settings, sid)
    assert (r.files_moved, r.files_added, r.files_missing) == (1, 0, 0)


async def test_missing_files_are_decided_per_source(engine, settings, other_root):
    lib = settings.library_root
    make_image(lib / "2020" / "a.jpg", 1)
    make_image(other_root / "b.jpg", 2)
    make_image(other_root / "c.jpg", 3)
    sid = await add_source(engine, other_root)
    first = await first_source_id(engine)
    await scan(engine, settings, first)
    await scan(engine, settings, sid)
    os.remove(other_root / "b.jpg")
    shutil.rmtree(lib / "2020")
    make_image(lib / "2021" / "z.jpg", 4)
    r = await scan(engine, settings, sid)
    assert (r.status, r.files_missing) == ("completed", 1)  # the library's missing file is not this scan's business
    assert {f["relative_path"]: f["status"] for f in await files(engine, first)} == {"2020/a.jpg": "present"}
    r = await scan(engine, settings, first)
    assert (r.status, r.files_missing, r.files_added) == ("completed", 1, 1)
    assert {f["relative_path"]: f["status"] for f in await files(engine, sid)} == {"b.jpg": "missing", "c.jpg": "present"}


async def test_one_thousand_limit_counts_per_source(engine, settings, other_root):
    lib = settings.library_root
    make_image(lib / "2020" / "keep1.jpg", 90)
    make_image(lib / "2020" / "keep2.jpg", 91)
    for i in range(5):
        make_image(other_root / f"{i}.jpg", i)
        make_image(lib / "2021" / f"{i}.jpg", 100 + i)
    sid = await add_source(engine, other_root)
    first = await first_source_id(engine)
    await scan(engine, settings, first)
    await scan(engine, settings, sid)
    settings.scan_max_missing = 3
    for i in range(4):  # 4 files go from the other source, 2 from the library
        os.remove(other_root / f"{i}.jpg")
    for i in range(2):
        os.remove(lib / "2021" / f"{i}.jpg")
    r = await scan(engine, settings, first)  # 2 missing here: under the limit although 6 are gone in all
    assert (r.status, r.files_missing) == ("completed", 2)
    r = await scan(engine, settings, sid)
    assert (r.status, r.error, r.files_missing) == ("failed", "too_many_missing", 0)
    assert await scalar(engine, "SELECT count(*) FROM asset_files WHERE source_id = :s AND status = 'present'", s=sid) == 5
    r = await scan(engine, settings, sid, allow_mass_missing=True)
    assert (r.status, r.files_missing) == ("completed", 4)


async def test_an_unreachable_source_fails_its_own_scan_and_marks_nothing(engine, settings, other_root, tmp_path):
    make_image(settings.library_root / "2020" / "a.jpg", 1)
    make_image(other_root / "b.jpg", 2)
    sid = await add_source(engine, other_root)
    first = await first_source_id(engine)
    await scan(engine, settings, first)
    await scan(engine, settings, sid)
    hidden = tmp_path / "unplugged"
    other_root.rename(hidden)
    r = await scan(engine, settings, sid)
    assert (r.status, r.error, r.files_missing) == ("failed", "library_unavailable", 0)
    r = await scan(engine, settings, sid, allow_mass_missing=True)  # an outage even then
    assert (r.status, r.error, r.files_missing) == ("failed", "library_unavailable", 0)
    other_root.mkdir()  # back, but looks empty
    r = await scan(engine, settings, sid, allow_mass_missing=True)
    assert (r.status, r.error, r.files_missing) == ("failed", "library_unavailable", 0)
    assert {f["status"] for f in await files(engine)} == {"present"}
    r = await scan(engine, settings, first)  # the other source is not affected
    assert (r.status, r.files_missing) == ("completed", 0)
    other_root.rmdir()
    hidden.rename(other_root)
    r = await scan(engine, settings, sid)
    assert (r.status, r.files_missing) == ("completed", 0)


async def test_a_new_empty_source_completes_and_a_source_without_path_fails(engine, settings, other_root):
    sid = await add_source(engine, other_root)
    r = await scan(engine, settings, sid)
    assert (r.status, r.error, r.files_seen) == ("completed", None, 0)
    async with engine.begin() as c:  # only the first source may be without a path, before the server's first start
        await c.execute(text("UPDATE sources SET path = NULL, path_key = NULL WHERE output_dir = ''"))
    r = await scan(engine, settings, await first_source_id(engine))
    assert (r.status, r.error) == ("failed", "library_unavailable")


async def test_a_removed_or_unknown_source_is_not_scanned(engine, settings, other_root):
    sid = await add_source(engine, other_root)
    async with engine.begin() as c:
        await c.execute(text("UPDATE sources SET removed_at = now() WHERE id = :i"), {"i": sid})
    with pytest.raises(SourceNotScannable):
        await scan(engine, settings, sid)
    with pytest.raises(SourceNotScannable):
        await scan(engine, settings, 9999)
    assert await scalar(engine, "SELECT count(*) FROM scan_runs") == 0


async def test_a_scan_must_name_its_source_once_there_are_two(engine, settings, other_root):
    from backend.sync.scanner import SourceNotNamed

    await add_source(engine, other_root)
    with pytest.raises(SourceNotNamed):
        await scan(engine, settings)


async def test_folder_scan_stays_in_its_source_and_everything_source_has_no_year_rule(engine, settings, other_root):
    make_image(other_root / "Trips" / "a.jpg", 1)
    make_image(other_root / "Trips" / "deep" / "b.jpg", 2)
    make_image(other_root / "Other" / "c.jpg", 3)
    sid = await add_source(engine, other_root)
    r = await scan(engine, settings, sid, folder_path="Trips")
    assert (r.status, r.files_added) == ("completed", 2)
    assert await scalar(engine, "SELECT folder_id IS NOT NULL FROM scan_runs WHERE id = :i", i=r.run_id)
    assert await scalar(engine, "SELECT count(*) FROM asset_files WHERE relative_path LIKE 'Other/%'") == 0
    os.remove(other_root / "Trips" / "a.jpg")
    r = await scan(engine, settings, sid, folder_path="Trips")
    assert r.files_missing == 1
    # A folder that is not in the first source's years is not scanned there.
    r = await scan(engine, settings, await first_source_id(engine), folder_path="Trips")
    assert r.files_added == 0


async def test_resume_scan_of_a_second_source_after_a_crash(engine, settings, other_root):
    for i in range(3):
        make_image(other_root / f"d{i}" / "a.jpg", 10 + i)
    sid = await add_source(engine, other_root)

    class Crash(BaseException):
        pass

    async def stop_after_d1(rel):
        if rel == "d1":
            raise Crash

    with pytest.raises(Crash):
        await scan(engine, settings, sid, options=ScanOptions(quiet_seconds=0, on_directory_done=stop_after_d1))
    assert await scalar(engine, "SELECT status FROM scan_runs") == "running"
    # Asking for the other source (or none) resumes the run that is running; its source is scanned.
    r = await scan(engine, settings, await first_source_id(engine))
    assert (r.status, r.source_id) == ("completed", sid)
    assert await scalar(engine, "SELECT count(*) FROM asset_files WHERE source_id = :s", s=sid) == 3
    assert await scalar(engine, "SELECT count(*) FROM scan_runs") == 1


# ---------------------------------------------------------------- the job (payload)


async def _run_scan_job(engine, settings, payload, user=None):
    from backend.core.config import Settings
    from backend.core.jobs import JobContext, claim_jobs
    from backend.sync.handlers import HANDLERS

    cs = Settings(
        database_url=settings.database_url,
        library_root=settings.library_root,
        data_dir=settings.data_dir,
        library_writable=True,
    )
    async with engine.begin() as c:
        await c.execute(
            text("SELECT enqueue_job('scan_library', 'library', NULL, CAST(:p AS jsonb))"),
            {"p": json.dumps(payload)},
        )
    (row,) = await claim_jobs(engine, ["scan_library"], 1)
    ctx = JobContext(row["id"], row["job_type"], row["asset_id"], row["payload"], cs, engine, row["lease_token"])
    await HANDLERS["scan_library"](ctx)
    assert ctx.finished
    return await rows(engine, "SELECT id, source_id, status, error, files_added, started_by FROM scan_runs ORDER BY id")


async def test_job_with_source_ids_makes_one_row_per_source_and_goes_on_after_a_failure(engine, settings, other_root, tmp_path):
    third = tmp_path / "third"
    make_image(settings.library_root / "2020" / "a.jpg", 1)
    make_image(other_root / "b.jpg", 2)
    third.mkdir()  # exists when added, then goes away
    sid = await add_source(engine, other_root, name="Other")
    sid3 = await add_source(engine, third, name="Third")
    first = await first_source_id(engine)
    third.rmdir()
    runs = await _run_scan_job(engine, settings, {"source_ids": [first, sid3, sid]})
    assert [(r["source_id"], r["status"], r["error"]) for r in runs] == [
        (first, "completed", None),
        (sid3, "failed", "library_unavailable"),
        (sid, "completed", None),
    ]
    assert [r["files_added"] for r in runs] == [1, 0, 1]


async def test_job_without_a_payload_scans_every_source_and_skips_removed_ones(engine, settings, other_root, tmp_path):
    removed = tmp_path / "removed"
    removed.mkdir()
    make_image(other_root / "b.jpg", 2)
    make_image(removed / "r.jpg", 3)
    sid = await add_source(engine, other_root, name="Other")
    gone = await add_source(engine, removed, name="Removed")
    async with engine.begin() as c:
        await c.execute(text("UPDATE sources SET removed_at = now() WHERE id = :i"), {"i": gone})
    first = await first_source_id(engine)
    runs = await _run_scan_job(engine, settings, {})
    assert [(r["source_id"], r["status"]) for r in runs] == [(first, "completed"), (sid, "completed")]
    # A removed source in `source_ids` is skipped without a row.
    runs = await _run_scan_job(engine, settings, {"source_ids": [gone, sid]})
    assert [r["source_id"] for r in runs] == [first, sid, sid]


async def test_job_resumes_a_running_scan_first_and_does_not_scan_its_source_twice(engine, settings, other_root):
    for i in range(3):
        make_image(other_root / f"d{i}" / "a.jpg", 20 + i)
    make_image(settings.library_root / "2020" / "z.jpg", 30)
    sid = await add_source(engine, other_root)
    first = await first_source_id(engine)

    class Crash(BaseException):
        pass

    async def stop(rel):
        if rel == "d0":
            raise Crash

    with pytest.raises(Crash):
        await scan(engine, settings, sid, options=ScanOptions(quiet_seconds=0, on_directory_done=stop))
    runs = await _run_scan_job(engine, settings, {"source_ids": [sid, first]})
    assert [(r["source_id"], r["status"]) for r in runs] == [(sid, "completed"), (first, "completed")]
    assert await scalar(engine, "SELECT count(*) FROM asset_files WHERE source_id = :s", s=sid) == 3


async def test_watcher_job_scans_a_folder_of_the_named_source(engine, settings, other_root):
    make_image(other_root / "Trips" / "a.jpg", 1)
    make_image(other_root / "Other" / "b.jpg", 2)
    sid = await add_source(engine, other_root)
    runs = await _run_scan_job(engine, settings, {"source_id": sid, "folder_path": "Trips"})
    assert [(r["source_id"], r["files_added"]) for r in runs] == [(sid, 1)]


async def test_job_from_the_api_scans_its_row_then_each_other_source_for_the_same_request(engine, settings, other_root, tmp_path, user_id):
    third = tmp_path / "third"
    third.mkdir()
    make_image(settings.library_root / "2020" / "a.jpg", 1)
    make_image(other_root / "b.jpg", 2)
    make_image(third / "c.jpg", 3)
    sid = await add_source(engine, other_root, name="Other")
    sid3 = await add_source(engine, third, name="Third")
    async with engine.begin() as c:  # what startScan makes: the first row, running, then the job
        rid = (
            await c.execute(
                text("INSERT INTO scan_runs (source_id, started_by, allow_mass_missing) VALUES (1, :u, true) RETURNING id"),
                {"u": user_id},
            )
        ).scalar_one()
    runs = await _run_scan_job(engine, settings, {"scan_run_id": rid, "source_ids": [sid, sid3]})
    assert [(r["id"], r["source_id"], r["status"], r["files_added"]) for r in runs] == [
        (rid, 1, "completed", 1),
        (rid + 1, sid, "completed", 1),
        (rid + 2, sid3, "completed", 1),
    ]
    assert {r["started_by"] for r in runs} == {user_id}
    assert await scalar(engine, "SELECT bool_and(allow_mass_missing) FROM scan_runs")


async def test_job_whose_run_is_over_skips_it_but_still_scans_the_rest(engine, settings, other_root):
    make_image(other_root / "b.jpg", 2)
    sid = await add_source(engine, other_root)
    async with engine.begin() as c:
        rid = (await c.execute(text("INSERT INTO scan_runs (source_id, status, finished_at) VALUES (1, 'completed', now()) RETURNING id"))).scalar_one()
    runs = await _run_scan_job(engine, settings, {"scan_run_id": rid, "source_ids": [sid]})
    assert [(r["source_id"], r["status"]) for r in runs] == [(1, "completed"), (sid, "completed")]
    assert runs[1]["files_added"] == 1


# ---------------------------------------------------------------- folder dates and event tags


def _old_folder_year(p):
    first = p.split("/", 1)[0]
    return int(first) if len(first) == 4 and first.isascii() and first.isdigit() else None


def _old_event(p):
    # The rule as it was before sources: the folders below the first folder, which was the year.
    folders = p.split("/")[1:-1]
    for i, folder in enumerate(folders):
        if event_tags.is_originals_dir(folder):
            break
        name = event_tags.event_name_of_folder(
            folder,
            directly_under_year=(i == 0),
            directly_under_month=(i == 1 and event_tags.is_month_component(folders[0])),
        )
        if name:
            return name
    return None


YEAR_LIBRARY_PATHS = [
    "2020/05/17/a.jpg",
    "2020/05/a.jpg",
    "2020/a.jpg",
    "2020/05/17/Eilat trip/b.jpg",
    "2015/07/12 Eilat/c.jpg",
    "2015/2015-07-12 Eilat trip/c.jpg",
    "2015/DCIM/100CANON/IMG_1.jpg",
    "2015/May/Birthday/x.jpg",
    "2015/05 - May/Birthday/x.jpg",
    "2015/Birthday/05/x.jpg",
    "2021/[Originals]/a.jpg",
    "2021/Party/[Originals]/a.jpg",
    "2018/12/31/New Year/ny.jpg",
    "1999/Trip 1999/p.jpg",
    "2022/13/05/x.jpg",
    "2022/00/05/x.jpg",
    "2019/05/32/x.jpg",
    "2019/10-03-2019 Hike/x.jpg",
    "2019/Camera/2019-07 Summer camp/x.jpg",
    "2030/05/x.jpg",
    "2000/\u05d9\u05d5\u05e0\u05d9/\u05d8\u05d9\u05d5\u05dc/x.jpg",  # Hebrew month, then a named folder
    "2000/new folder/x.jpg",
]


@pytest.mark.parametrize("path", YEAR_LIBRARY_PATHS)
async def test_year_folder_library_gets_exactly_the_results_it_had(path):
    """In a source of year folders the year is the first folder, so the new rule changes nothing."""
    now = datetime(2026, 6, 1)
    assert event_tags.event_name_for_path(path) == _old_event(path)
    assert metadata.folder_year_of(path) == _old_folder_year(path)
    # date_from_folders: the old function, kept here as an oracle, on the same input.
    assert metadata.date_from_folders(path, now) == _old_date_from_folders(path, now)


def _old_date_from_folders(relative_path, now):
    import re
    from calendar import monthrange

    m = metadata
    comps = [c for c in relative_path.split("/")[:-1] if c.lower() != "[originals]"]
    if not comps:
        return None
    best = None
    for comp in comps[1:]:
        mm = m._DIR_DMY.match(comp)
        if mm:
            dt = m._make(int(mm.group(3)), int(mm.group(2)), int(mm.group(1)))
            if dt and m.plausible(dt, now):
                best = (dt, "day")
                continue
        mm = m._DIR_ISO.match(comp)
        if mm:
            y, mo, d = int(mm.group(1)), int(mm.group(2)), mm.group(3)
            if 1 <= mo <= 12 and m.MIN_YEAR <= y:
                dt = m._make(y, mo, int(d)) if d else m._make(y, mo, 1)
                if dt and m.plausible(dt, now):
                    best = (dt, "day" if d else "month")
    if best:
        return best
    year = _old_folder_year(comps[0])
    if year is None or year < m.MIN_YEAR:
        return None
    month = day = None
    if len(comps) > 1 and re.fullmatch(r"\d{1,2}", comps[1]) and 1 <= int(comps[1]) <= 12:
        month = int(comps[1])
        if len(comps) > 2 and re.fullmatch(r"\d{1,2}", comps[2]):
            d = int(comps[2])
            if 1 <= d <= monthrange(year, month)[1]:
                day = d
    if month is None:
        return datetime(year, 1, 1), "year"
    if day is None:
        return datetime(year, month, 1), "month"
    return datetime(year, month, day), "day"


NOW = datetime(2026, 6, 1)


async def test_dates_in_a_source_that_holds_everything_start_at_the_first_year_folder():
    f = lambda p: metadata.date_from_folders(p, NOW)  # noqa: E731
    assert f("Phone/2019/05/17/a.jpg") == (datetime(2019, 5, 17), "day")
    assert f("Phone/Backups/2019/05/a.jpg") == (datetime(2019, 5, 1), "month")
    assert f("Pictures/2019/a.jpg") == (datetime(2019, 1, 1), "year")
    assert f("Pictures/2019/2019-07-04 Fireworks/a.jpg") == (datetime(2019, 7, 4), "day")
    # A date in a folder name needs no year folder; above the year folder nothing counts.
    assert f("Camera/2015-07-12 Eilat/a.jpg") == (datetime(2015, 7, 12), "day")
    assert f("2015-07-12 Eilat/2019/05/a.jpg") == (datetime(2019, 5, 1), "month")
    # No year and no date in any folder: unknown. A year folder that is not a plausible year: unknown.
    assert f("Phone/Camera/a.jpg") is None
    assert f("a.jpg") is None
    assert f("Misc/1850/05/a.jpg") is None
    assert metadata.folder_year_of("Phone/2019/a.jpg") == 2019
    assert metadata.folder_year_of("Phone/a.jpg") is None
    assert metadata.folder_year_of("2019") is None  # a file name is not a folder


async def test_events_in_a_source_that_holds_everything():
    e = event_tags.event_name_for_path
    assert e("Phone/2019/05/17/Eilat trip/a.jpg") == "Eilat trip"  # from the year folder on
    assert e("Phone/2019/05/17/a.jpg") is None
    assert e("Phone/2019/May/Eilat trip/a.jpg") == "Eilat trip"  # a month folder below the year is skipped
    assert e("Phone/2019/Eilat trip/05/a.jpg") == "Eilat trip"
    # Without a year folder every folder counts, from the top; a month name at the top says nothing.
    assert e("Eilat trip/a.jpg") == "Eilat trip"
    assert e("Wedding 2012/Photos/a.jpg") == "Wedding 2012"
    assert e("May/Hike/a.jpg") == "Hike"
    assert e("DCIM/100CANON/a.jpg") is None
    assert e("a.jpg") is None
    assert e("Trips/[Originals]/a.jpg") == "Trips"
    assert e("[Originals]/a.jpg") is None


async def test_derive_tags_reads_each_file_relative_to_its_source(engine, settings, other_root):
    make_image(settings.library_root / "2020" / "05" / "Eilat trip" / "a.jpg", 1)
    make_image(other_root / "Holidays" / "2019" / "Beach day" / "b.jpg", 2)
    sid = await add_source(engine, other_root)
    await scan(engine, settings, await first_source_id(engine))
    await scan(engine, settings, sid)
    from backend.sync.tags import wanted_tags

    async with engine.connect() as c:
        got = {}
        for r in (await c.execute(text("SELECT asset_id, file_name FROM asset_files"))).all():
            got[r.file_name] = [t for t in await wanted_tags(c, r.asset_id) if t[1] == "event"]
    assert got == {"a.jpg": [("Eilat trip", "event")], "b.jpg": [("Beach day", "event")]}


# ---------------------------------------------------------------- resolver


async def test_resolver_takes_source_root_and_path(engine, settings, other_root, tmp_path):
    sid = await add_source(engine, other_root)
    make_image(other_root / "Trips" / "a.jpg", 1)
    out = settings.output_root
    local_first = out / "files" / "2020" / "05"
    local_other = out / "sources" / str(sid) / "files" / "Trips"
    make_image(local_first / "a_edit.jpg", 2)
    make_image(local_other / "a_edit.jpg", 3)
    async with engine.connect() as c:
        first = await load_source(c, await first_source_id(engine))
        second = await load_source(c, sid)
    assert first.output_dir == "" and second.output_dir == f"sources/{sid}"
    assert resolve_in(settings, second, "library", "Trips/a.jpg") == (other_root / "Trips" / "a.jpg").resolve()
    assert resolve_in(settings, second, "local", "Trips/a_edit.jpg") == (local_other / "a_edit.jpg").resolve()
    assert resolve_in(settings, first, "local", "2020/05/a_edit.jpg") == (local_first / "a_edit.jpg").resolve()
    with open_file(settings, second, "library", "Trips/a.jpg") as f:
        assert f.read(2) == b"\xff\xd8"
    # The same relative path is a different file in each source and root.
    assert resolve_in(settings, first, "library", "Trips/a.jpg") != resolve_in(settings, second, "library", "Trips/a.jpg")
    for bad in ["", "..", "../other/b.jpg", "Trips/../../x", "/abs", "C:/x", "a\\b", "Trips//a.jpg"]:
        with pytest.raises(PathOutsideLibrary):
            resolve_in(settings, second, "library", bad)
    # Unknown root, no path and a bad output folder are errors, not guesses.
    with pytest.raises(OSError):
        resolve_in(settings, second, "elsewhere", "a.jpg")
    with pytest.raises(OSError):
        resolve_in(settings, SourceInfo(9, "x", None, "everything", None, ""), "library", "a.jpg")
    for bad_dir in ["../escape", "sources/0", "sources/1/../2", "/abs", "sources/"]:
        with pytest.raises(OSError):
            resolve_in(settings, SourceInfo(9, "x", str(other_root), "everything", None, bad_dir), "local", "a.jpg")


async def test_resolver_refuses_a_link_that_leaves_the_source(engine, settings, other_root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    make_image(outside / "secret.jpg", 1)
    _link(outside, other_root / "link")
    sid = await add_source(engine, other_root)
    async with engine.connect() as c:
        src = await load_source(c, sid)
    with pytest.raises(PathOutsideLibrary):
        resolve_in(settings, src, "library", "link/secret.jpg")


async def test_sidecar_target_follows_the_table(engine, settings, other_root):
    sid = await add_source(engine, other_root)
    async with engine.connect() as c:
        first = await load_source(c, await first_source_id(engine))
        second = await load_source(c, sid)
    out = settings.output_root
    settings.library_writable = False
    assert sidecar_path(settings, first, "library", "2020/a.jpg") == (out / "sidecars" / "2020" / "a.jpg.xmp")
    assert sidecar_path(settings, second, "library", "Trips/a.jpg") == (out / "sources" / str(sid) / "sidecars" / "Trips" / "a.jpg.xmp")
    files_dir = out / "sources" / str(sid) / "files"
    files_dir.mkdir(parents=True)
    assert sidecar_path(settings, second, "local", "Trips/a_x.jpg") == files_dir.resolve() / "Trips" / "a_x.jpg.xmp"
    for bad in ["../x.jpg", "a/../../x", "/x"]:
        with pytest.raises(PathOutsideLibrary):
            sidecar_path(settings, second, "library", bad)
    settings.library_writable = True
    assert sidecar_path(settings, second, "library", "Trips/a.jpg") == (other_root.resolve() / "Trips" / "a.jpg.xmp")


async def test_writes_to_a_library_root_are_refused_while_it_is_read_only(settings):
    from backend.sync.library import LibraryReadOnly, resolve_for_write

    src = SourceInfo(2, "x", str(settings.library_root), "everything", None, "sources/2")
    settings.library_writable = False
    with pytest.raises(LibraryReadOnly):
        resolve_for_write(settings, src, "library", "a.jpg")
    assert not (settings.output_root / "sources" / "2" / "files").exists()
    assert resolve_for_write(settings, src, "local", "a.jpg").parent == (settings.output_root / "sources" / "2" / "files").resolve()
    assert (settings.output_root / "sources" / "2" / "files").is_dir()
    settings.library_writable = True
    assert resolve_for_write(settings, src, "library", "a.jpg").name == "a.jpg"


async def test_view_keeps_other_settings(settings):
    src = SourceInfo(2, "x", str(settings.library_root), "everything", None, "sources/2")
    v = view_for(settings, src)
    assert v.library_root == settings.library_root and v.scan_max_missing == settings.scan_max_missing
    assert v.output_root == settings.output_root
    with pytest.raises(AttributeError):
        v.no_such_setting  # noqa: B018


# ---------------------------------------------------------------- hidden


async def test_a_photo_of_a_removed_source_is_hidden_and_comes_back_without_new_jobs(engine, settings, other_root):
    make_image(other_root / "a.jpg", 1)
    sid = await add_source(engine, other_root)
    await scan(engine, settings, sid)
    aid = await scalar(engine, "SELECT id FROM assets")
    async with engine.connect() as c:
        assert not await visibility.is_hidden(c, aid)
    async with engine.begin() as c:
        await c.execute(text("UPDATE sources SET removed_at = now() WHERE id = :i"), {"i": sid})
    async with engine.connect() as c:
        assert await visibility.is_hidden(c, aid)
    async with engine.begin() as c:
        await c.execute(text("UPDATE sources SET removed_at = NULL WHERE id = :i"), {"i": sid})
    async with engine.connect() as c:
        assert not await visibility.is_hidden(c, aid)
    assert visibility.visible_file_sql("x") == (
        "(NOT x.in_originals AND x.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL) "
        "AND x.folder_id NOT IN (SELECT id FROM folders WHERE NOT in_scope))"
    )


async def test_the_same_files_in_a_new_source_make_the_photo_visible_and_queue_only_missing_jobs(engine, settings, other_root, tmp_path):
    make_image(other_root / "a.jpg", 1)
    sid = await add_source(engine, other_root, name="Old")
    await scan(engine, settings, sid)
    aid = await scalar(engine, "SELECT id FROM assets")
    async with engine.begin() as c:
        # The photo went through previews and the AI worker.
        await c.execute(text("UPDATE assets SET previews_at = now() WHERE id = :a"), {"a": aid})
        await c.execute(text("DELETE FROM jobs"))
        await c.execute(text("UPDATE sources SET removed_at = now() WHERE id = :i"), {"i": sid})
        mid = (await c.execute(text("INSERT INTO ai_models (kind, provider, name, version, is_active) VALUES ('embedding', 'local', 'e', '1', true) RETURNING id"))).scalar_one()
        await c.execute(
            text("INSERT INTO asset_embeddings (asset_id, model_id, embedding) VALUES (:a, :m, array_fill(0.1::real, ARRAY[768])::vector)"),
            {"a": aid, "m": mid},
        )
    new_root = tmp_path / "new"
    new_root.mkdir()
    shutil.copy(other_root / "a.jpg", new_root / "copy.jpg")
    sid2 = await add_source(engine, new_root, name="New")  # overlaps nothing: the old one is removed
    r = await scan(engine, settings, sid2)
    assert (r.files_added, r.files_moved, r.extra["new_assets"]) == (1, 0, 0)  # a copy of the known photo
    assert await scalar(engine, "SELECT count(*) FROM assets") == 1
    queued = {x["job_type"] for x in await rows(engine, "SELECT job_type FROM jobs")}
    assert "detect_faces" not in queued and "embed_image" not in queued  # it has its embedding
    assert "describe_image" in queued  # no description yet
    assert await scalar(engine, "SELECT count(*) FROM scan_assets") == 1  # only the first scan recorded it


# ---------------------------------------------------------------- moves stay inside a source


def _writable(settings):
    settings.library_writable = True
    return settings


async def test_a_move_in_a_second_source_uses_that_sources_folder(engine, settings, other_root, user_id):
    _writable(settings)
    make_image(other_root / "a" / "x.jpg", 1)
    (other_root / "b").mkdir()
    make_image(other_root / "b" / "known.jpg", 2)
    (other_root / "a" / "x.jpg.xmp").write_text("<x/>")
    # The same relative path in the first source, to prove nothing there is touched.
    make_image(settings.library_root / "2020" / "05" / "a.jpg", 9)
    sid = await add_source(engine, other_root)
    await scan(engine, settings, sid)
    await scan(engine, settings, await first_source_id(engine))
    f = (await rows(engine, "SELECT id, revision FROM asset_files WHERE file_name = 'x.jpg'"))[0]
    dest = await scalar(engine, "SELECT id FROM folders WHERE relative_path = 'b' AND source_id = :s", s=sid)
    res = await move_files(engine, settings, [MoveRequest(f["id"], f["revision"], dest)], requested_by=user_id)
    assert [r.status for r in res] == ["done"]
    assert (other_root / "b" / "x.jpg").exists() and (other_root / "b" / "x.jpg.xmp").exists()
    assert not (other_root / "a" / "x.jpg").exists()
    op = (await rows(engine, "SELECT source_id, status FROM fs_operations"))[0]
    assert (op["source_id"], op["status"]) == (sid, "done")
    row = (await rows(engine, "SELECT source_id, relative_path FROM asset_files WHERE id = :i", i=f["id"]))[0]
    assert (row["source_id"], row["relative_path"]) == (sid, "b/x.jpg")
    # The token that the trigger made names the source too.
    assert {t["source_id"] for t in await rows(engine, "SELECT source_id FROM suppression_tokens")} == {sid}


async def test_a_move_into_a_folder_of_another_source_is_refused_and_touches_nothing(engine, settings, other_root, user_id):
    _writable(settings)
    make_image(other_root / "x.jpg", 1)
    make_image(settings.library_root / "2020" / "05" / "a.jpg", 2)
    sid = await add_source(engine, other_root)
    await scan(engine, settings, sid)
    await scan(engine, settings, await first_source_id(engine))
    f = (await rows(engine, "SELECT id, revision FROM asset_files WHERE file_name = 'x.jpg'"))[0]
    foreign = await scalar(engine, "SELECT id FROM folders WHERE relative_path = '2020/05'")
    before = sorted(p.name for p in other_root.iterdir()), sorted(p.name for p in (settings.library_root / "2020" / "05").iterdir())
    res = await move_files(engine, settings, [MoveRequest(f["id"], f["revision"], foreign)], requested_by=user_id)
    assert [(r.status, r.error_code) for r in res] == [("failed", "io_error")]
    after = sorted(p.name for p in other_root.iterdir()), sorted(p.name for p in (settings.library_root / "2020" / "05").iterdir())
    assert before == after
    assert await scalar(engine, "SELECT source_id FROM asset_files WHERE id = :i", i=f["id"]) == sid


@pytest.mark.parametrize("crash", ["after_pending_commit", "before_rename", "after_rename", "after_sidecar", "after_fsync", "before_db_commit"])
async def test_crash_at_every_step_of_a_move_in_a_second_source_recovers_in_that_source(engine, settings, other_root, user_id, crash):
    class Crash(BaseException):
        pass

    _writable(settings)
    make_image(other_root / "a" / "x.jpg", 1)
    (other_root / "a" / "x.jpg.xmp").write_text("<x/>")
    (other_root / "b").mkdir()
    make_image(other_root / "b" / "k.jpg", 2)
    make_image(settings.library_root / "2020" / "x.jpg", 3)  # same name elsewhere, other source
    sid = await add_source(engine, other_root)
    await scan(engine, settings, sid)
    await scan(engine, settings, await first_source_id(engine))
    f = (await rows(engine, "SELECT id, revision FROM asset_files WHERE relative_path = 'a/x.jpg'"))[0]
    dest = await scalar(engine, "SELECT id FROM folders WHERE relative_path = 'b' AND source_id = :s", s=sid)

    def hook(step):
        if step == crash:
            raise Crash

    moves.STEP_HOOK = hook
    try:
        with pytest.raises(Crash):
            await move_files(engine, settings, [MoveRequest(f["id"], f["revision"], dest)], requested_by=user_id)
    finally:
        moves.STEP_HOOK = None
    await recover_pending(engine, settings)
    assert await scalar(engine, "SELECT status FROM fs_operations") == "done"
    assert (other_root / "b" / "x.jpg").exists() and not (other_root / "a" / "x.jpg").exists()
    assert (other_root / "b" / "x.jpg.xmp").exists()
    assert (settings.library_root / "2020" / "x.jpg").exists()  # the other source is untouched
    assert await scalar(engine, "SELECT relative_path FROM asset_files WHERE id = :i", i=f["id"]) == "b/x.jpg"


async def test_recovery_waits_for_an_unreachable_source_but_not_for_the_others(engine, settings, other_root, user_id, tmp_path):
    _writable(settings)
    make_image(other_root / "a" / "x.jpg", 1)
    (other_root / "b").mkdir()
    make_image(other_root / "b" / "k.jpg", 2)
    make_image(settings.library_root / "2020" / "05" / "p.jpg", 3)
    (settings.library_root / "2020" / "06").mkdir()
    make_image(settings.library_root / "2020" / "06" / "q.jpg", 4)
    sid = await add_source(engine, other_root)
    first = await first_source_id(engine)
    await scan(engine, settings, sid)
    await scan(engine, settings, first)

    class Crash(BaseException):
        pass

    async def crash_move(src_name, dest_path, source):
        f = (await rows(engine, "SELECT id, revision FROM asset_files WHERE file_name = :n", n=src_name))[0]
        dest = await scalar(engine, "SELECT id FROM folders WHERE relative_path = :p AND source_id = :s", p=dest_path, s=source)

        def hook(step):
            if step == "after_pending_commit":
                raise Crash

        moves.STEP_HOOK = hook
        try:
            with pytest.raises(Crash):
                await move_files(engine, settings, [MoveRequest(f["id"], f["revision"], dest)], requested_by=user_id)
        finally:
            moves.STEP_HOOK = None

    await crash_move("x.jpg", "b", sid)
    await crash_move("p.jpg", "2020/06", first)
    hidden = tmp_path / "unplugged"
    other_root.rename(hidden)
    counts = await recover_pending(engine, settings)
    assert counts["pending"] == 1 and counts["done"] == 1
    assert (settings.library_root / "2020" / "06" / "p.jpg").exists()
    st = {r["source_id"]: r["status"] for r in await rows(engine, "SELECT source_id, status FROM fs_operations")}
    assert st == {first: "done", sid: "pending"}
    hidden.rename(other_root)
    await recover_pending(engine, settings)
    assert (other_root / "b" / "x.jpg").exists()
    assert {r["status"] for r in await rows(engine, "SELECT status FROM fs_operations")} == {"done"}
