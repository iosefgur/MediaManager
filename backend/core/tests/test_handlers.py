import asyncio
import io
import json
import os

import asyncpg
import pytest
from PIL import Image
from sqlalchemy import text

from backend.core.db import asyncpg_dsn
from backend.core.handlers import HANDLERS
from backend.core.jobs import enqueue
from backend.core.previews import preview_path
from backend.core.runner import JobRunner, load_handlers


def jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (3000, 2000), "blue").save(out, "JPEG")
    return out.getvalue()


async def make_asset(engine, settings, name: str, data: bytes | None, status="present"):
    folder = settings.library_root / "2020" / "05"
    folder.mkdir(parents=True, exist_ok=True)
    if data is not None:
        (folder / name).write_bytes(data)
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        for parent, part in ((root, "2020"), (None, "05")):
            parent = parent or fid
            path = (await conn.execute(text("SELECT relative_path FROM folders WHERE id = :i"), {"i": parent})).scalar_one()
            row = (await conn.execute(text("SELECT id FROM folders WHERE parent_id = :p AND name = :n"), {"p": parent, "n": part})).first()
            fid = row[0] if row else (await conn.execute(
                text("INSERT INTO folders (parent_id, parent_path, name) VALUES (:p, :pp, :n) RETURNING id"),
                {"p": parent, "pp": path, "n": part})).scalar_one()
        h = os.urandom(32)
        aid = (await conn.execute(text("INSERT INTO assets (content_hash, byte_size, mime_type) VALUES (:h, 10, 'image/jpeg') RETURNING id"), {"h": h})).scalar_one()
        await conn.execute(
            text("INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, status, missing_since)"
                 " SELECT :a, id, relative_path, :n, 10, 1, :s, CASE WHEN CAST(:s AS text) = 'missing' THEN now() END FROM folders WHERE id = :f"),
            {"a": aid, "f": fid, "n": name, "s": status})
        job = await enqueue(conn, "make_previews", f"asset:{aid}", aid)
    return aid, h, job


async def run_until_settled(settings, engine, job):
    runner = JobRunner(settings, engine, dict(HANDLERS))
    task = asyncio.create_task(runner.run())
    try:
        async with asyncio.timeout(20):
            while True:
                async with engine.connect() as conn:
                    r = (await conn.execute(text("SELECT status, error_code, attempts FROM jobs WHERE id = :i"), {"i": job})).one()
                if r.status in ("done", "failed"):
                    return r
                await asyncio.sleep(0.1)
    finally:
        runner.stop()
        await task


async def test_make_previews_end_to_end(settings, engine):
    aid, h, job = await make_asset(engine, settings, "ok.jpg", jpeg())
    listener = await asyncpg.connect(asyncpg_dsn(settings.database_url))
    got = []
    await listener.add_listener("mm_events", lambda *a: got.append(json.loads(a[3])))
    try:
        r = await run_until_settled(settings, engine, job)
        assert r.status == "done"
        await asyncio.sleep(0.3)
    finally:
        await listener.close()
    assert Image.open(preview_path(settings.data_dir, h, "preview")).size == (1600, 1067)
    assert Image.open(preview_path(settings.data_dir, h, "thumb")).size == (320, 213)
    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT previews_at, width, height FROM assets WHERE id = :i"), {"i": aid})).one()
    assert row.previews_at is not None and (row.width, row.height) == (3000, 2000)
    assert any(e["type"] == "asset.changed" and e["data"] == {"asset_ids": [aid], "aspects": ["previews"]} for e in got)
    assert (settings.library_root / "2020" / "05" / "ok.jpg").read_bytes() == jpeg()  # untouched


async def test_ai_jobs_follow_previews_when_enabled(settings, engine):
    on = settings.model_copy(update={"enqueue_ai_jobs": True})
    aid, _, job = await make_asset(engine, on, "ai.jpg", jpeg())
    await run_until_settled(on, engine, job)
    async with engine.connect() as conn:
        types = set((await conn.execute(text("SELECT job_type FROM jobs WHERE asset_id = :i"), {"i": aid})).scalars())
    assert {"detect_faces", "embed_image", "describe_image"} <= types


async def test_corrupt_file_fails_without_retry_and_without_names(settings, engine):
    _, _, job = await make_asset(engine, settings, "bad-name.jpg", b"this is not a picture")
    r = await run_until_settled(settings, engine, job)
    assert (r.status, r.error_code, r.attempts) == ("failed", "corrupt_image", 1)
    async with engine.connect() as conn:
        msg = (await conn.execute(text("SELECT error_message FROM jobs WHERE id = :i"), {"i": job})).scalar_one()
    assert "bad-name" not in msg


async def test_read_error_is_set_on_corrupt_files_and_cleared_when_previews_work(settings, engine):
    aid, h, job = await make_asset(engine, settings, "bad2.jpg", b"not an image at all")
    r = await run_until_settled(settings, engine, job)
    assert (r.status, r.error_code) == ("failed", "corrupt_image")
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT read_error FROM assets WHERE id = :i"), {"i": aid})).scalar_one() == "corrupt_image"
    (settings.library_root / "2020" / "05" / "bad2.jpg").write_bytes(jpeg())  # fixed in place
    async with engine.begin() as conn:
        job = await enqueue(conn, "make_previews", f"asset:{aid}", aid)
    r = await run_until_settled(settings, engine, job)
    assert r.status == "done"
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT read_error FROM assets WHERE id = :i"), {"i": aid})).scalar_one() is None


async def test_file_gone_from_disk_and_missing_row(settings, engine):
    _, _, job = await make_asset(engine, settings, "vanished.jpg", None)
    r = await run_until_settled(settings, engine, job)
    assert (r.status, r.error_code) == ("failed", "file_missing")
    _, _, job = await make_asset(engine, settings, "marked.jpg", jpeg(), status="missing")
    r = await run_until_settled(settings, engine, job)
    assert (r.status, r.error_code) == ("failed", "file_missing")


def test_handler_loading_merges_modules_and_skips_missing_ones():
    handlers = load_handlers()
    assert "make_previews" in handlers
    with pytest.raises(RuntimeError, match="two handlers"):
        load_handlers(("backend.core.handlers", "backend.core.handlers"))
    assert load_handlers(("backend.nonexistent.handlers",)) == {}
