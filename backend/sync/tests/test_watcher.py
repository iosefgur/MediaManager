from __future__ import annotations

import asyncio
import os

import pytest
from sqlalchemy import text

from backend.sync.scanner import ScanOptions, scan_library
from backend.sync.watcher import LibraryWatcher

from .conftest import make_image, rows, scalar

pytestmark = pytest.mark.asyncio


def watcher(engine, settings, **kw):
    w = LibraryWatcher(engine, settings, debounce_seconds=5, **kw)
    w._root = os.path.realpath(settings.library_root)
    return w


async def requested(engine):
    return sorted(
        r["p"]
        for r in await rows(
            engine, "SELECT payload->>'folder_path' AS p FROM jobs WHERE job_type = 'scan_library'"
        )
    )


async def test_debounce_and_coalescing(engine, settings):
    w = watcher(engine, settings)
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
    w = watcher(engine, settings)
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
    w = watcher(engine, settings)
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
    w = LibraryWatcher(engine, settings, debounce_seconds=0.3, polling=True, poll_interval=0.3)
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
