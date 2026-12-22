from __future__ import annotations

import pytest
from sqlalchemy import text

from backend.sync.scanner import ScanOptions, scan_library

from .conftest import file_state, make_image, rows, scalar

pytestmark = pytest.mark.asyncio
OPT = ScanOptions(quiet_seconds=0)


async def test_first_scan_imports_and_second_scan_changes_nothing(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "05" / "17" / "a.jpg", 1)
    make_image(root / "2020" / "05" / "17" / "b.PNG", 2)
    make_image(root / "1999" / "x.jpg", 3)
    (root / "2020" / "notes.txt").write_text("hi")
    make_image(root / "1996" / "old.jpg", 4)  # outside the years
    make_image(root / "Misc" / "other.jpg", 5)  # not a year folder
    make_image(root / "2020" / ".mm-12.tmp", 6)  # temporary file
    before = file_state(root)

    s1 = await scan_library(engine, settings, options=OPT)
    assert s1.status == "completed"
    assert (s1.files_seen, s1.files_added, s1.files_failed) == (3, 3, 0)
    assert await scalar(engine, "SELECT count(*) FROM assets") == 3
    assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = 'extract_metadata'") == 3
    assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = 'make_previews'") == 3

    async def snapshot():
        return (
            await rows(
                engine,
                "SELECT id, asset_id, relative_path, byte_size, mtime_ns, status, revision FROM asset_files ORDER BY id",
            ),
            await rows(engine, "SELECT id, content_hash, revision FROM assets ORDER BY id"),
            await rows(engine, "SELECT id, relative_path FROM folders ORDER BY id"),
            await scalar(engine, "SELECT count(*) FROM jobs"),
        )

    snap = await snapshot()
    s2 = await scan_library(engine, settings, options=OPT)
    assert (s2.files_seen, s2.files_added, s2.files_changed, s2.files_moved, s2.files_missing) == (
        3,
        0,
        0,
        0,
        0,
    )
    assert await snapshot() == snap
    assert file_state(root) == before


async def test_year_scope_no_upper_limit_by_default(engine, settings):
    root = settings.library_root
    make_image(root / "2027" / "a.jpg", 1)
    make_image(root / "1997" / "a.jpg", 2)
    make_image(root / "1996" / "a.jpg", 3)
    make_image(root / "2027 old" / "a.jpg", 4)
    make_image(root / "202" / "a.jpg", 5)
    make_image(root / "20277" / "a.jpg", 6)
    make_image(root / "2027" / "sub" / "b.jpg", 7)
    s = await scan_library(engine, settings, options=OPT)
    assert s.status == "completed" and s.files_added == 3
    tops = await rows(
        engine, "SELECT DISTINCT split_part(relative_path, '/', 1) AS t FROM asset_files ORDER BY 1"
    )
    assert [r["t"] for r in tops] == ["1997", "2027"]


async def test_first_year_of_the_source_limits_and_lowering_it_marks_nothing(engine, settings):
    root = settings.library_root
    make_image(root / "2026" / "a.jpg", 1)
    make_image(root / "1999" / "a.jpg", 2)
    async with engine.begin() as c:
        await c.execute(text("UPDATE sources SET first_year = 2000"))
    s = await scan_library(engine, settings, options=OPT)
    assert s.files_added == 1
    # Raising the first year later must not mark the files below it as missing: they are out of scope.
    async with engine.begin() as c:
        await c.execute(text("UPDATE sources SET first_year = 2020"))
    s = await scan_library(engine, settings, options=OPT)
    assert s.status == "completed" and s.files_missing == 0
