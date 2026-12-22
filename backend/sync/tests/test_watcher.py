from __future__ import annotations

import asyncio
import os

import pytest
from sqlalchemy import text

from backend.sync.library import load_source
from backend.sync.scanner import ScanOptions, scan_library
from backend.sync.watcher import LibraryWatcher, SourceWatcher, is_local_disk

from .conftest import add_source, first_source_id, make_image, rows, scalar

pytestmark = pytest.mark.asyncio


async def watcher(engine, settings, source_id=None, root=None, **kw):
    async with engine.connect() as c:
        source = await load_source(c, source_id or await first_source_id(engine))
    w = SourceWatcher(engine, settings, source, debounce_seconds=5, **kw)
    w._root = os.path.realpath(root or settings.library_root)  # noqa: ASYNC240
    return w


async def load_source_of(engine, source_id=None):
    async with engine.connect() as c:
        return await load_source(c, source_id or await first_source_id(engine))


async def requested(engine):
    return sorted(
        r["p"]
        for r in await rows(
            engine, "SELECT payload->>'folder_path' AS p FROM jobs WHERE job_type = 'scan_library'"
        )
    )


async def test_debounce_and_coalescing(engine, settings):
    w = await watcher(engine, settings)
    w.feed("2020/05/a.jpg", is_directory=False, now=0)
    w.feed("2020/05/b.jpg", is_directory=False, now=3)
    w.feed("2020/06/c.jpg", is_directory=False, now=1)
    assert await w.flush(now=4) == []  # too fresh
    assert await w.flush(now=7) == ["2020/06"]  # 2020/05 saw an event at 3
    assert await w.flush(now=9) == ["2020/05"]
    assert await requested(engine) == ["2020/05", "2020/06"]
    await w.flush(now=100)
    w.feed("2020/05/a.jpg", is_directory=False, now=200)
    w.feed("2020/05/x/b.jpg", is_directory=False, now=200)
    assert await w.flush(now=210) == ["2020/05"]  # the parent covers the subfolder
    assert (
        await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = 'scan_library'") == 2
    )  # same key: one live job


async def test_filters(engine, settings):
    w = await watcher(engine, settings)
    for rel, d in [
        ("1996/a.jpg", False),
        ("Misc/a.jpg", False),
        ("2020/notes.txt", False),
        ("2020/.mm-3.tmp", False),
        ("2020/@eaDir/a.jpg", False),
        ("a.jpg", False),
        ("2027 old", True),
        ("2020/.hidden", True),
    ]:
        w.feed(rel, is_directory=d, now=0)
    assert await w.flush(now=100) == []


async def test_suppressed_paths_do_not_request_scans(engine, settings, user_id):
    make_image(settings.library_root / "2020" / "a.jpg", 1)
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    async with engine.begin() as c:
        await c.execute(
            text(
                """INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
               SELECT 'move_file', f.id, '2020/a.jpg', '2020/z/a.jpg', a.content_hash, :u
               FROM asset_files f JOIN assets a ON a.id = f.asset_id"""
            ),
            {"u": user_id},
        )
    w = await watcher(engine, settings)
    w.feed("2020/A.JPG", is_directory=False, now=0)  # source, any case
    w.feed("2020/z/a.jpg", is_directory=False, now=0)
    assert await w.flush(now=10) == []
    w.feed("2020/z/other.jpg", is_directory=False, now=0)  # not covered by a token
    assert await w.flush(now=10) == ["2020/z"]
    async with engine.begin() as c:
        await c.execute(text("UPDATE suppression_tokens SET expires_at = now() - interval '1 second'"))
    w.feed("2020/a.jpg", is_directory=False, now=20)
    assert await w.flush(now=30) == ["2020"]


async def test_new_year_folder_is_picked_up_end_to_end(engine, settings):
    """Polling observer on a real folder; then the job's payload drives a scan of the new year."""
    make_image(settings.library_root / "2026" / "a.jpg", 1)
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    w = SourceWatcher(
        engine, settings, await load_source_of(engine), debounce_seconds=0.3, polling=True, poll_interval=0.3
    )
    stop = asyncio.Event()
    task = asyncio.create_task(w.run(stop))
    try:
        await asyncio.sleep(1.0)
        make_image(settings.library_root / "2027" / "01" / "new.jpg", 2)
        for _ in range(60):
            await asyncio.sleep(0.25)
            if "2027" in await requested(engine) or "2027/01" in await requested(engine):
                break
        paths = await requested(engine)
        assert paths and paths[0].startswith("2027")
    finally:
        stop.set()
        await asyncio.wait_for(task, 10)
    s = await scan_library(engine, settings, folder_path=paths[0], options=ScanOptions(quiet_seconds=0))
    assert s.files_added == 1
    assert await scalar(engine, "SELECT count(*) FROM asset_files WHERE relative_path LIKE '2027/%'") == 1


async def test_jobs_name_the_source_and_use_its_own_key(engine, settings):
    w = await watcher(engine, settings)
    w.feed("2020/05/a.jpg", is_directory=False, now=0)
    assert await w.flush(now=10) == ["2020/05"]
    job = (await rows(engine, "SELECT dedupe_key, payload FROM jobs WHERE job_type = 'scan_library'"))[0]
    sid = await first_source_id(engine)
    assert job["dedupe_key"] == f"folder:{sid}:2020/05"
    assert job["payload"] == {"source_id": sid, "folder_path": "2020/05"}


async def test_everything_source_watches_every_folder_but_not_its_root_files(engine, settings, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    sid = await add_source(engine, other, name="Other")
    w = await watcher(engine, settings, sid, root=other)
    for rel, d in [
        ("Trips/Eilat/a.jpg", False),  # any folder is in scope
        ("1996/b.jpg", False),  # no year rule here
        ("loose.jpg", False),  # directly in the source folder: left to the scheduled scan
        ("Trips/@eaDir/c.jpg", False),
        ("New folder", True),
    ]:
        w.feed(rel, is_directory=d, now=0)
    assert await w.flush(now=100) == ["1996", "New folder", "Trips/Eilat"]
    keys = sorted(r["k"] for r in await rows(engine, "SELECT dedupe_key AS k FROM jobs WHERE job_type = 'scan_library'"))
    assert keys == [f"folder:{sid}:1996", f"folder:{sid}:new folder", f"folder:{sid}:trips/eilat"]


async def test_tokens_of_another_source_do_not_suppress(engine, settings, user_id, tmp_path):
    make_image(settings.library_root / "2020" / "a.jpg", 1)
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    other = tmp_path / "other"
    other.mkdir()
    sid = await add_source(engine, other, name="Other")
    async with engine.begin() as c:
        await c.execute(
            text(
                """INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
                   SELECT 'move_file', f.id, '2020/a.jpg', '2020/z/a.jpg', a.content_hash, :u
                   FROM asset_files f JOIN assets a ON a.id = f.asset_id"""
            ),
            {"u": user_id},
        )
    first = await watcher(engine, settings)
    first.feed("2020/a.jpg", is_directory=False, now=0)
    assert await first.flush(now=10) == []  # the library's own token
    second = await watcher(engine, settings, sid, root=other)
    second.feed("2020/a.jpg", is_directory=False, now=0)  # same relative path in another source
    assert await second.flush(now=10) == ["2020"]


async def test_manager_watches_local_sources_only_and_follows_changes(engine, settings, tmp_path):
    local = tmp_path / "local"
    share = tmp_path / "share"
    local.mkdir()
    share.mkdir()
    sid_local = await add_source(engine, local, name="Local")
    sid_share = await add_source(engine, share, name="Share")
    first = await first_source_id(engine)
    shares = {os.path.realpath(share)}  # noqa: ASYNC240
    manager = LibraryWatcher(
        engine, settings, polling=True, poll_interval=0.3, is_local=lambda p: os.path.realpath(p) not in shares
    )
    try:
        await manager._reconcile()
        assert manager.watched == sorted([first, sid_local])  # the share is not watched
        # A new source is picked up, a removed one is dropped, a share is never watched.
        third = tmp_path / "third"
        third.mkdir()
        sid_third = await add_source(engine, third, name="Third")
        async with engine.begin() as c:
            await c.execute(text("UPDATE sources SET removed_at = now() WHERE id = :i"), {"i": sid_local})
        await manager._reconcile()
        assert manager.watched == sorted([first, sid_third])
        assert sid_share not in manager.watched
    finally:
        for _k, _w, observer in list(manager._active.values()):
            observer.stop()


@pytest.mark.skipif(os.name != "nt", reason="a share path of this form is Windows only")
async def test_a_network_path_is_not_a_local_disk():
    assert not is_local_disk("\\\\server\\share\\Pics")
