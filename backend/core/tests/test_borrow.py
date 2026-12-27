"""The `borrow_from_photos` job (docs/architecture.md, "People in videos"): the handler, its events,
and the 24-hour `library` run of the NAS runner. The rule itself is tested with migration 0020."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime

import asyncpg
import pytest
from sqlalchemy import text

from backend.api.tests.aihelp import FACE_MODEL, make_face, make_model, unit, wipe
from backend.api.tests.test_assets import asset as photo
from backend.api.tests.test_assets import folder
from backend.api.tests.video_world import video_asset
from backend.core import runner as runner_module
from backend.core.db import asyncpg_dsn
from backend.core.handlers import HANDLERS
from backend.core.jobs import enqueue
from backend.core.runner import JobRunner
from backend.core.security import hash_password_sync

DAY = datetime(2024, 6, 1, 14, 0)


@pytest.fixture
async def lib(engine):
    """A folder with one photo (a person confirmed on it) and one video 10 minutes later."""
    await _clean(engine)
    model = await make_model(engine, "face", FACE_MODEL)
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        fid = await folder(conn, root, "Borrow Test")
        user = (await conn.execute(text(
            "INSERT INTO users (username, display_name, password_hash) VALUES ('bw', 'bw', :p) RETURNING id"),
            {"p": hash_password_sync("correct horse battery")})).scalar_one()
        pid = (await conn.execute(text("INSERT INTO persons (name, created_by) VALUES ('Mira Tall', :u) RETURNING id"),
                                  {"u": user})).scalar_one()
        p, _ = await photo(conn, fid, "p.jpg", DAY)
        v, _ = await video_asset(conn, fid, "v.mp4", datetime(2024, 6, 1, 14, 10))
    await make_face(engine, p, model, unit(512, (1, 1.0)), person=pid, status="confirmed", user_id=user)
    yield {"folder": fid, "photo": p, "video": v, "person": pid, "user": user}
    await _clean(engine)


async def _clean(engine):
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL session_replication_role = replica"))
        for name in ("video_people", "video_person_changes", "asset_locations", "asset_dates", "asset_files",
                     "asset_tags", "jobs"):
            await conn.execute(text(f"DELETE FROM {name}"))
        await conn.execute(text("DELETE FROM assets"))
        await conn.execute(text("DELETE FROM users WHERE username = 'bw'"))
        await conn.execute(text("DELETE FROM folders WHERE name = 'Borrow Test'"))
    await wipe(engine)


async def run_job(settings, engine, job_id):
    runner = JobRunner(settings, engine, dict(HANDLERS))
    runner._next_borrow = float("inf")  # only the job of the test (the start-up run has its own test)
    task = asyncio.create_task(runner.run())
    try:
        async with asyncio.timeout(20):
            while True:
                async with engine.connect() as conn:
                    status = (await conn.execute(text("SELECT status FROM jobs WHERE id = :i"), {"i": job_id})).scalar_one()
                if status in ("done", "failed"):
                    return status
                await asyncio.sleep(0.1)
    finally:
        runner.stop()
        await task


class Events:
    def __init__(self, settings):
        self.settings, self.got = settings, []

    async def __aenter__(self):
        self.conn = await asyncpg.connect(asyncpg_dsn(self.settings.database_url))
        await self.conn.add_listener("mm_events", lambda *a: self.got.append(json.loads(a[3])))
        return self

    async def __aexit__(self, *exc):
        await asyncio.sleep(0.3)
        await self.conn.close()

    def of(self, kind):
        return [e["data"] for e in self.got if e["type"] == kind]


async def put(engine, key, asset_id=None):
    async with engine.begin() as conn:
        return await enqueue(conn, "borrow_from_photos", key, asset_id)


async def test_the_job_of_one_video_stores_the_guess_and_sends_events(settings, engine, lib):
    await _drain_jobs(engine)  # the triggers queued the video when the face and dates were stored
    job = await put(engine, f"asset:{lib['video']}", lib["video"])
    async with Events(settings) as ev:
        assert await run_job(settings, engine, job) == "done"
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT person_id, status, photo_count, evidence_asset_ids FROM video_people"
                                        " WHERE asset_id = :a"), {"a": lib["video"]})).all()
    assert [tuple(r) for r in rows] == [(lib["person"], "probable", 1, [lib["photo"]])]
    assert {"asset_ids": [lib["video"]], "aspects": ["people"]} in ev.of("asset.changed")
    assert {"person_id": lib["person"], "merged_into_id": None} in ev.of("person.changed")


async def test_a_run_that_changes_nothing_sends_nothing(settings, engine, lib):
    for _ in range(2):
        job = await put(engine, f"asset:{lib['video']}", lib["video"])
        async with Events(settings) as ev:
            assert await run_job(settings, engine, job) == "done"
    assert ev.of("asset.changed") == [] and ev.of("person.changed") == []


async def test_the_place_and_the_people_in_one_event(settings, engine, lib):
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO asset_locations (asset_id, source, lat, lon, status)"
                                " VALUES (:a, 'exif_gps', 10, 20, 'auto')"), {"a": lib["photo"]})
    job = await put(engine, f"asset:{lib['video']}", lib["video"])
    async with Events(settings) as ev:
        assert await run_job(settings, engine, job) == "done"
    assert ev.of("asset.changed") == [{"asset_ids": [lib["video"]], "aspects": ["people", "location"]}]
    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT lat, lon, location_source, location_is_approximate FROM assets"
                                       " WHERE id = :a"), {"a": lib["video"]})).one()
    assert tuple(row) == (10, 20, "same_folder_photos", True)


async def test_a_job_for_a_photo_cannot_be_queued(engine, lib):
    with pytest.raises(Exception, match="video"):
        await put(engine, f"asset:{lib['photo']}", lib["photo"])


async def test_the_library_job_covers_every_video_and_sends_one_resync_over_200(settings, engine, lib):
    async with engine.begin() as conn:
        ids = (await conn.execute(text(
            "INSERT INTO assets (content_hash, byte_size, mime_type, asset_type, duration_ms, width, height)"
            " SELECT sha256(CAST(g AS text)::bytea), 1, 'video/mp4', 'video', 1000, 10, 10"
            " FROM generate_series(1, 205) g RETURNING id"))).scalars().all()
        await conn.execute(text(
            "INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
            " SELECT a, f.id, f.relative_path, 'x' || a || '.mp4', 1, 1 FROM unnest(CAST(:ids AS bigint[])) a,"
            " folders f WHERE f.id = :f"), {"ids": ids, "f": lib["folder"]})
        await conn.execute(text(
            "INSERT INTO asset_dates (asset_id, source, taken_at, precision)"
            " SELECT a, 'video_tags', timestamp '2024-06-01 14:05', 'second' FROM unnest(CAST(:ids AS bigint[])) a"),
            {"ids": ids})
    await _drain_jobs(engine)  # the triggers queued the videos; the library run does it all at once
    job = await put(engine, "library")
    async with Events(settings) as ev:
        assert await run_job(settings, engine, job) == "done"
    async with engine.connect() as conn:
        n = (await conn.execute(text("SELECT count(DISTINCT asset_id) FROM video_people"))).scalar_one()
    assert n == 206  # the 205 and the video of the fixture
    assert ev.of("resync") == [{"reason": "bulk_change"}] and ev.of("asset.changed") == []
    assert ev.of("person.changed") == [{"person_id": lib["person"], "merged_into_id": None}]


async def _drain_jobs(engine):
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'borrow_from_photos'"))


async def test_the_runner_queues_the_library_run_at_start_and_then_every_24_hours(settings, engine, lib, monkeypatch):
    await _drain_jobs(engine)
    r = JobRunner(settings, engine, dict(HANDLERS))
    await r._maybe_queue_borrow()
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT dedupe_key, asset_id, status, priority FROM jobs"
                                        " WHERE job_type = 'borrow_from_photos'"))).all()
    assert [tuple(x) for x in rows] == [("library", None, "queued", 35)]
    await r._maybe_queue_borrow()  # the next one is 24 hours away
    await _drain_jobs(engine)
    await r._maybe_queue_borrow()
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'borrow_from_photos'"))).scalar_one() == 0
    assert 23.9 * 3600 < r._next_borrow - runner_module.time.monotonic() <= 24 * 3600
    r._next_borrow = 0.0  # a day later
    await r._maybe_queue_borrow()
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'borrow_from_photos'"))).scalar_one() == 1


async def test_a_runner_without_the_handler_queues_nothing(settings, engine, lib):
    await _drain_jobs(engine)
    r = JobRunner(settings, engine, {"make_previews": HANDLERS["make_previews"]})
    await r._maybe_queue_borrow()
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'borrow_from_photos'"))).scalar_one() == 0


async def test_the_whole_runner_runs_the_library_job_once_at_start(settings, engine, lib):
    await _drain_jobs(engine)
    r = JobRunner(settings, engine, dict(HANDLERS))
    task = asyncio.create_task(r.run())
    try:
        async with asyncio.timeout(20):
            while True:
                async with engine.connect() as conn:
                    got = (await conn.execute(text("SELECT status FROM jobs WHERE job_type = 'borrow_from_photos'"
                                                   " AND dedupe_key = 'library'"))).all()
                if got and all(s == "done" for (s,) in got):
                    break
                await asyncio.sleep(0.1)
        await asyncio.sleep(0.5)
    finally:
        r.stop()
        await task
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'borrow_from_photos'"
                                        " AND dedupe_key = 'library'"))).scalar_one() == 1
        assert (await conn.execute(text("SELECT count(*) FROM video_people WHERE asset_id = :a"),
                                   {"a": lib["video"]})).scalar_one() == 1
