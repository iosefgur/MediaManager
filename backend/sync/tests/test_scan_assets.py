"""Photos a scan created are recorded in scan_assets (docs/architecture.md, "Scans: schedule and report").

Libraries are synthetic and temporary; the database is a throwaway copy of the migrated template.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil

import asyncpg
import pytest
from sqlalchemy import text

from backend.sync.scanner import ScanOptions, scan_library

from .conftest import make_image, rows, scalar

pytestmark = pytest.mark.asyncio
OPT = ScanOptions(quiet_seconds=0)


async def scan(engine, settings, **kw):
    kw.setdefault("options", OPT)
    return await scan_library(engine, settings, **kw)


async def recorded(engine, run_id: int) -> dict[str, str]:
    """{relative path: kind} of the photos recorded for a run."""
    res = await rows(
        engine,
        """SELECT af.relative_path, sa.kind FROM scan_assets sa
           JOIN asset_files af ON af.asset_id = sa.asset_id
           WHERE sa.scan_run_id = :r""",
        r=run_id,
    )
    return {r["relative_path"]: r["kind"] for r in res}


async def test_new_photos_are_recorded_as_added_and_a_rescan_records_nothing(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "05" / "a.jpg", 1)
    make_image(root / "2020" / "05" / "b.jpg", 2)
    make_image(root / "2021" / "c.png", 3)
    s1 = await scan(engine, settings)
    assert await recorded(engine, s1.run_id) == {
        "2020/05/a.jpg": "added",
        "2020/05/b.jpg": "added",
        "2021/c.png": "added",
    }
    assert await scalar(engine, "SELECT photos_recorded FROM scan_runs WHERE id = :i", i=s1.run_id) is True
    s2 = await scan(engine, settings)
    assert s2.run_id != s1.run_id
    assert await scalar(engine, "SELECT count(*) FROM scan_assets WHERE scan_run_id = :r", r=s2.run_id) == 0
    assert await scalar(engine, "SELECT count(*) FROM scan_assets") == 3  # unchanged

    # A new photo in a later scan belongs to that scan only.
    make_image(root / "2020" / "05" / "d.jpg", 4)
    s3 = await scan(engine, settings)
    assert await recorded(engine, s3.run_id) == {"2020/05/d.jpg": "added"}
    assert await scalar(engine, "SELECT count(*) FROM scan_assets") == 4


async def test_new_content_at_a_known_path_is_changed(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    s1 = await scan(engine, settings)
    old = await scalar(engine, "SELECT asset_id FROM scan_assets WHERE scan_run_id = :r", r=s1.run_id)
    make_image(root / "2020" / "a.jpg", 2, size=(50, 30))  # another program saved over it
    s2 = await scan(engine, settings)
    assert s2.files_changed == 1
    assert await recorded(engine, s2.run_id) == {"2020/a.jpg": "changed"}
    new = await scalar(engine, "SELECT asset_id FROM scan_assets WHERE scan_run_id = :r", r=s2.run_id)
    assert new != old
    assert await scalar(engine, "SELECT replaces_id FROM assets WHERE id = :i", i=new) == old


async def test_overwrite_with_content_already_known_records_nothing(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    make_image(root / "2020" / "b.jpg", 2)
    await scan(engine, settings)
    shutil.copyfile(root / "2020" / "b.jpg", root / "2020" / "a.jpg")
    os.utime(root / "2020" / "a.jpg", (1_500_000_000, 1_500_000_000))
    s = await scan(engine, settings)
    assert s.files_changed == 1 and s.extra["new_assets"] == 0
    assert await scalar(engine, "SELECT count(*) FROM scan_assets WHERE scan_run_id = :r", r=s.run_id) == 0
    assert await scalar(engine, "SELECT count(*) FROM assets") == 2


async def test_copy_move_and_missing_record_nothing(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    make_image(root / "2020" / "gone.jpg", 2)
    await scan(engine, settings)
    shutil.copy2(root / "2020" / "a.jpg", root / "2020" / "copy.jpg")  # new copy of a known photo
    (root / "2020" / "x").mkdir()
    shutil.move(root / "2020" / "a.jpg", root / "2020" / "x" / "a.jpg")  # a move
    os.remove(root / "2020" / "gone.jpg")  # a missing file
    s = await scan(engine, settings)
    assert (s.files_added, s.files_moved, s.files_missing) == (1, 1, 1)
    assert await scalar(engine, "SELECT count(*) FROM scan_assets WHERE scan_run_id = :r", r=s.run_id) == 0


async def test_added_and_changed_in_one_scan_and_kind_matches_replaces_id(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    await scan(engine, settings)
    make_image(root / "2020" / "a.jpg", 5, size=(50, 30))
    make_image(root / "2020" / "new.jpg", 6)
    s = await scan(engine, settings)
    assert await recorded(engine, s.run_id) == {"2020/a.jpg": "changed", "2020/new.jpg": "added"}
    bad = await scalar(
        engine,
        """SELECT count(*) FROM scan_assets sa JOIN assets a ON a.id = sa.asset_id
           WHERE (sa.kind = 'changed') <> (a.replaces_id IS NOT NULL)""",
    )
    assert bad == 0


async def test_folder_scan_records_into_its_own_run(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "x" / "a.jpg", 1)
    make_image(root / "2021" / "b.jpg", 2)
    await scan(engine, settings)
    make_image(root / "2020" / "x" / "new.jpg", 3)
    make_image(root / "2021" / "other.jpg", 4)  # outside the scanned folder
    s = await scan(engine, settings, folder_path="2020/x")
    assert await recorded(engine, s.run_id) == {"2020/x/new.jpg": "added"}
    assert await scalar(engine, "SELECT folder_id IS NOT NULL FROM scan_runs WHERE id = :i", i=s.run_id)
    s2 = await scan(engine, settings)  # the whole library finds the other one
    assert await recorded(engine, s2.run_id) == {"2021/other.jpg": "added"}


async def test_resumed_scan_records_each_photo_once_under_the_same_run(engine, settings):
    root = settings.library_root
    for y in ("2019", "2020", "2021"):
        for sub in ("a", "b"):
            for i in range(3):
                make_image(root / y / sub / f"{i}.jpg", hash((y, sub, i)) % 100000)

    class Crash(BaseException):
        pass

    seen: list[str] = []

    async def crash_after_four(rel):
        seen.append(rel)
        if len(seen) == 4:
            raise Crash

    with pytest.raises(Crash):
        await scan(engine, settings, options=ScanOptions(quiet_seconds=0, on_directory_done=crash_after_four))
    run = await scalar(engine, "SELECT id FROM scan_runs WHERE status = 'running'")
    part = await scalar(engine, "SELECT count(*) FROM scan_assets WHERE scan_run_id = :r", r=run)
    assert 0 < part < 18
    assert part == await scalar(engine, "SELECT count(*) FROM assets")  # recorded with the asset

    s = await scan(engine, settings)
    assert s.run_id == run and s.status == "completed"
    assert await scalar(engine, "SELECT count(*) FROM scan_assets WHERE scan_run_id = :r", r=run) == 18
    assert await scalar(engine, "SELECT count(*) FROM scan_assets") == 18
    # A second pass over the finished run changes nothing.
    s3 = await scan(engine, settings)
    assert await scalar(engine, "SELECT count(*) FROM scan_assets WHERE scan_run_id = :r", r=s3.run_id) == 0
    assert await scalar(engine, "SELECT count(*) FROM scan_assets") == 18


async def test_resumed_scan_from_before_recording_imports_but_records_nothing(engine, settings):
    root = settings.library_root
    for i in range(4):
        make_image(root / "2020" / f"d{i}" / "a.jpg", 100 + i)

    class Crash(BaseException):
        pass

    n = 0

    async def crash_after_two(rel):
        nonlocal n
        n += 1
        if n == 2:
            raise Crash

    with pytest.raises(Crash):
        await scan(engine, settings, options=ScanOptions(quiet_seconds=0, on_directory_done=crash_after_two))
    run = await scalar(engine, "SELECT id FROM scan_runs WHERE status = 'running'")
    # Pretend the run began before migration 0015.
    async with engine.begin() as c:
        await c.execute(text("DELETE FROM scan_assets WHERE scan_run_id = :r"), {"r": run})
        await c.execute(text("UPDATE scan_runs SET photos_recorded = false WHERE id = :r"), {"r": run})
    s = await scan(engine, settings)
    assert s.run_id == run and s.status == "completed" and s.files_failed == 0
    assert await scalar(engine, "SELECT count(*) FROM asset_files") == 4
    assert await scalar(engine, "SELECT count(*) FROM scan_assets WHERE scan_run_id = :r", r=run) == 0
    assert await scalar(engine, "SELECT count(*) FROM scan_issues") == 0


async def test_scan_changed_goes_to_everyone_without_paths(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "secret_name.jpg", 1)
    dsn = settings.database_url
    listener = await asyncpg.connect(dsn)
    got: list[dict] = []
    await listener.add_listener("mm_events", lambda _c, _p, _ch, payload: got.append(json.loads(payload)))
    try:
        await scan(engine, settings)
        await asyncio.sleep(0.3)
    finally:
        await listener.close()
    scans = [e for e in got if e["type"] == "scan.changed"]
    assert scans and scans[-1]["data"]["status"] == "completed"
    assert all("audience" not in e for e in scans)  # no audience means everybody
    assert "secret_name" not in json.dumps(scans)
