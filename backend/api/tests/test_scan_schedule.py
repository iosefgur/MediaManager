"""The weekly scan (docs/architecture.md, "Scans: schedule and report")."""

import pytest
from sqlalchemy import text

from backend.core.config import Settings
from backend.core.jobs import enqueue
from backend.core.scans import queue_scheduled_scan


@pytest.fixture(autouse=True)
async def clean(engine):
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs"))
        await conn.execute(text("DELETE FROM scan_runs"))
    yield
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs"))
        await conn.execute(text("DELETE FROM scan_runs"))


async def tick(engine, days=7):
    async with engine.begin() as conn:
        return await queue_scheduled_scan(conn, days)


async def first_source(engine):
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT id FROM sources WHERE output_dir = ''"))).scalar_one()


async def jobs(engine):
    async with engine.connect() as conn:
        return (await conn.execute(text(
            "SELECT status, dedupe_key, payload FROM jobs WHERE job_type = 'scan_library'"))).all()


async def scan(engine, status, ago, folder=False, started_ago=None):
    """A scan that finished `ago` before now (and started `started_ago`, default the same)."""
    async with engine.begin() as conn:
        fid = (await conn.execute(text("SELECT id FROM folders LIMIT 1"))).scalar() if folder else None
        await conn.execute(text(
            "INSERT INTO scan_runs (status, folder_id, started_at, finished_at) VALUES (:s, :f,"
            " now() - CAST(CAST(:st AS text) AS interval), CASE WHEN :s = 'running' THEN NULL ELSE now() - CAST(CAST(:a AS text) AS interval) END)"),
            {"s": status, "f": fid, "a": ago, "st": started_ago or ago})


def test_the_interval_is_in_days_and_replaces_minutes():
    assert Settings.model_fields["scan_interval_days"].default == 7
    assert "scan_interval_minutes" not in Settings.model_fields


async def test_the_first_scan_is_queued_once_and_without_a_run_id(engine):
    assert await tick(engine) is True
    [job] = await jobs(engine)
    first = await first_source(engine)
    assert (job.status, job.dedupe_key, job.payload) == ("queued", "library", {"source_ids": [first]})
    assert await tick(engine) is False  # one live job is never enqueued onto
    assert len(await jobs(engine)) == 1


@pytest.mark.parametrize("status,ago,started,expected", [
    ("completed", "1 day", None, False),             # completed within the week
    ("completed", "6 days 23 hours", None, False),
    ("completed", "8 days", None, True),             # older than the week
    ("completed", "8 days", "8 days 1 hour", True),
    ("failed", "30 days", "25 hours", True),         # failures do not count as a completed scan
    ("failed", "1 hour", "2 hours", False),          # started less than a day ago: not again
    ("failed", "20 hours", "21 hours", False),
    ("cancelled", "10 days", "10 days", True),
])
async def test_when_the_scan_is_due(engine, status, ago, started, expected):
    await scan(engine, status, ago, started_ago=started)
    assert await tick(engine) is expected
    assert len(await jobs(engine)) == (1 if expected else 0)


async def test_a_failed_scan_is_tried_once_a_day(engine):
    await scan(engine, "failed", "23 hours", started_ago="24 hours 5 minutes")  # started more than a day ago
    assert await tick(engine) is True


async def test_a_recent_folder_scan_does_not_count_as_the_weekly_scan(engine):
    await scan(engine, "completed", "1 hour", folder=True)
    assert await tick(engine) is True


async def test_a_running_scan_or_a_live_job_blocks(engine):
    await scan(engine, "running", "30 days")
    assert await tick(engine) is False
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM scan_runs"))
        await enqueue(conn, "scan_library", "folder:2012/05")  # a watcher scan, any key
    assert await tick(engine) is False
    assert len(await jobs(engine)) == 1


async def test_the_interval_setting_is_used(engine):
    await scan(engine, "completed", "2 days")
    assert await tick(engine, days=7) is False
    assert await tick(engine, days=1) is True
