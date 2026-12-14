import asyncio

from sqlalchemy import text

from backend.core.cli import _requeue
from backend.core.handlers import HANDLERS
from backend.core.jobs import enqueue
from backend.core.runner import JobRunner
from backend.core.tests.test_handlers import jpeg, make_asset


async def test_unreachable_library_is_retried_not_failed(settings, engine, tmp_path):
    _, _, job = await make_asset(engine, settings, "share-down.jpg", jpeg())
    down = settings.model_copy(update={"library_root": tmp_path / "no-such-share"})
    runner = JobRunner(down, engine, dict(HANDLERS))
    task = asyncio.create_task(runner.run())
    try:
        async with asyncio.timeout(20):
            while True:
                async with engine.connect() as conn:
                    r = (await conn.execute(text("SELECT status, error_code FROM jobs WHERE id = :i"), {"i": job})).one()
                if r.error_code:
                    break
                await asyncio.sleep(0.1)
    finally:
        runner.stop()
        await task
    assert (r.status, r.error_code) == ("queued", "library_unavailable")


async def _fail(engine, job_id, code):
    async with engine.begin() as conn:
        await conn.execute(
            text("UPDATE jobs SET status = 'failed', error_code = :c, finished_at = now() WHERE id = :i"),
            {"c": code, "i": job_id},
        )


async def _types(engine, aid):
    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT job_type, status FROM jobs WHERE asset_id = :a"), {"a": aid})
        return sorted(rows.all())


async def test_requeue(settings, engine, capsys):
    # a: previews failed with file_missing, file present -> make_previews again
    a, _, ja = await make_asset(engine, settings, "rq-a.jpg", jpeg())
    await _fail(engine, ja, "file_missing")
    # b: failed for another reason -> left alone
    b, _, jb = await make_asset(engine, settings, "rq-b.jpg", jpeg())
    await _fail(engine, jb, "corrupt_image")
    # c: file_missing but the only file is marked missing -> left alone
    c, _, jc = await make_asset(engine, settings, "rq-c.jpg", jpeg(), status="missing")
    await _fail(engine, jc, "file_missing")
    # d: previews done, visible -> AI jobs; e: previews done, hidden original -> none
    d, _, jd = await make_asset(engine, settings, "rq-d.jpg", jpeg())
    e, _, je = await make_asset(engine, settings, "rq-e.jpg", jpeg())
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE jobs SET status = 'done', finished_at = now() WHERE id = ANY(:j)"), {"j": [jd, je]})
        await conn.execute(text("UPDATE assets SET previews_at = now() WHERE id = ANY(:a)"), {"a": [d, e]})
        parent = (await conn.execute(text("SELECT id, relative_path FROM folders WHERE relative_path = '2020/05'"))).one()
        fid = (await conn.execute(
            text("INSERT INTO folders (parent_id, parent_path, name) VALUES (:p, :pp, '[Originals]')"
                 " ON CONFLICT (path_key) DO UPDATE SET name = folders.name RETURNING id"),
            {"p": parent.id, "pp": parent.relative_path})).scalar_one()
        await conn.execute(
            text("UPDATE asset_files SET folder_id = :f, folder_path = '2020/05/[Originals]' WHERE asset_id = :a"),
            {"f": fid, "a": e})
        await conn.execute(text("DELETE FROM jobs WHERE asset_id = :a AND job_type = 'embed_image'"), {"a": d})
        await enqueue(conn, "detect_faces", f"asset:{d}", d)  # d already has this one

    # f: metadata unreadable, file present -> extract_metadata again; g: same but file missing -> left alone
    f, _, jf = await make_asset(engine, settings, "rq-f.jpg", jpeg())
    g, _, jg = await make_asset(engine, settings, "rq-g.jpg", jpeg(), status="missing")
    async with engine.begin() as conn:
        for aid in (f, g):
            await conn.execute(text("DELETE FROM jobs WHERE asset_id = :a"), {"a": aid})
            await enqueue(conn, "extract_metadata", f"asset:{aid}", aid)
            await conn.execute(
                text("UPDATE jobs SET status = 'failed', error_code = 'unreadable', finished_at = now()"
                     " WHERE asset_id = :a"), {"a": aid})

    dry = await _requeue(settings, True)
    assert dry["extract_metadata"] >= 1
    assert await _types(engine, f) == [("extract_metadata", "failed")]
    assert dry["make_previews"] >= 1 and dry["embed_image"] >= 1
    assert await _types(engine, a) == [("make_previews", "failed")]  # dry run changed nothing

    await _requeue(settings, False)
    assert ("make_previews", "queued") in await _types(engine, a)
    assert await _types(engine, b) == [("make_previews", "failed")]
    assert await _types(engine, c) == [("make_previews", "failed")]
    got = {t for t, _ in await _types(engine, d)}
    assert {"detect_faces", "embed_image"} <= got
    assert [t for t, _ in await _types(engine, d)].count("detect_faces") == 1
    assert [t for t, _ in await _types(engine, e)] == ["make_previews"]

    assert ("extract_metadata", "queued") in await _types(engine, f)
    assert await _types(engine, g) == [("extract_metadata", "failed")]

    again = await _requeue(settings, False)  # nothing left to do for these assets
    assert again["make_previews"] == 0
    assert again["extract_metadata"] == 0
