import asyncio

from sqlalchemy import text

from backend.core.cli import _requeue
from backend.core.handlers import HANDLERS
from backend.core.jobs import enqueue
from backend.core.runner import JobRunner
from backend.core.tests.test_handlers import jpeg, make_asset


async def test_unreachable_library_is_retried_not_failed(settings, engine, tmp_path):
    _, _, job = await make_asset(engine, settings, "share-down.jpg", jpeg())
    async with engine.begin() as conn:  # the share is down: the first source's folder is not there
        row = (await conn.execute(text("SELECT id, path, path_key FROM sources WHERE output_dir = ''"))).one()
        await conn.execute(text("UPDATE sources SET path = :p, path_key = :k WHERE id = :i"),
                           {"p": str(tmp_path / "no-such-share"), "k": f"/no-such-share-{row.id}", "i": row.id})
    runner = JobRunner(settings, engine, dict(HANDLERS))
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
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE sources SET path = :p, path_key = :k WHERE id = :i"),
                               {"p": row.path, "k": row.path_key, "i": row.id})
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
                 " ON CONFLICT (source_id, path_key) DO UPDATE SET name = folders.name RETURNING id"),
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


# ---- finished jobs are deleted after 7 days: a missing job row is not "never processed" ----


async def _bare(engine, settings, name, previews=True):
    """A visible photo with previews and no job row at all (its jobs were cleaned up)."""
    aid, _, _ = await make_asset(engine, settings, name, jpeg())
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE asset_id = :a"), {"a": aid})
        if previews:
            await conn.execute(text("UPDATE assets SET previews_at = now() WHERE id = :a"), {"a": aid})
    return aid


async def _model(conn, kind):
    return (await conn.execute(
        text("INSERT INTO ai_models (kind, provider, name, version, is_active)"
             " VALUES (:k, 'local', :k, 'rq', false)"
             " ON CONFLICT (kind, provider, name, version) DO UPDATE SET name = ai_models.name RETURNING id"),
        {"k": kind})).scalar_one()


async def _add_embedding(conn, aid, model):
    await conn.execute(
        text("INSERT INTO asset_embeddings (asset_id, model_id, embedding)"
             " VALUES (:a, :m, array_fill(0.1::real, ARRAY[768])::vector)"), {"a": aid, "m": model})


async def _add_face(conn, aid, model):
    await conn.execute(
        text("INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding)"
             " VALUES (:a, :m, 0.1, 0.1, 0.2, 0.2, 0.9, array_fill(0.1::real, ARRAY[512])::vector)"),
        {"a": aid, "m": model})


async def _add_description(conn, aid, model):
    await conn.execute(
        text("INSERT INTO asset_descriptions (asset_id, source, model_id, language, body, status)"
             " VALUES (:a, 'ai', :m, 'en', 'a photo', 'auto')"), {"a": aid, "m": model})


AI = {"detect_faces", "embed_image", "describe_image"}


async def _queued(engine, aid):
    return {t for t, _ in await _types(engine, aid)}


async def test_requeue_skips_photos_whose_finished_jobs_were_deleted(settings, engine):
    fm_model = None
    done_all = await _bare(engine, settings, "rq2-all.jpg")  # face, embedding, description: all done
    no_faces = await _bare(engine, settings, "rq2-nofaces.jpg")  # embedding + description, no face found
    fresh = await _bare(engine, settings, "rq2-fresh.jpg")  # never processed
    async with engine.begin() as conn:
        fm_model = await _model(conn, "face")
        em_model = await _model(conn, "embedding")
        dm_model = await _model(conn, "caption")
        await _add_face(conn, done_all, fm_model)
        for aid in (done_all, no_faces):
            await _add_embedding(conn, aid, em_model)
            await _add_description(conn, aid, dm_model)

    await _requeue(settings, False)
    assert await _queued(engine, done_all) == set()  # nothing: every result is there
    assert await _queued(engine, no_faces) == set()  # no faces is a result too (the embedding shows it ran)
    assert await _queued(engine, fresh) == AI  # truly unprocessed: all three


async def test_requeue_each_ai_type_checks_its_own_result(settings, engine):
    only_emb = await _bare(engine, settings, "rq3-emb.jpg")  # embedding only: description still missing
    only_desc = await _bare(engine, settings, "rq3-desc.jpg")  # description only: embedding and faces missing
    async with engine.begin() as conn:
        em_model = await _model(conn, "embedding")
        dm_model = await _model(conn, "caption")
        await _add_embedding(conn, only_emb, em_model)
        await _add_description(conn, only_desc, dm_model)

    await _requeue(settings, False)
    assert await _queued(engine, only_emb) == {"describe_image"}
    assert await _queued(engine, only_desc) == {"detect_faces", "embed_image"}


async def test_requeue_hidden_and_without_previews_stay_out(settings, engine):
    no_previews = await _bare(engine, settings, "rq4-np.jpg", previews=False)
    hidden = await _bare(engine, settings, "rq4-hid.jpg")
    async with engine.begin() as conn:
        parent = (await conn.execute(text("SELECT id, relative_path FROM folders WHERE relative_path = '2020/05'"))).one()
        fid = (await conn.execute(
            text("INSERT INTO folders (parent_id, parent_path, name) VALUES (:p, :pp, '[Originals]')"
                 " ON CONFLICT (source_id, path_key) DO UPDATE SET name = folders.name RETURNING id"),
            {"p": parent.id, "pp": parent.relative_path})).scalar_one()
        await conn.execute(
            text("UPDATE asset_files SET folder_id = :f, folder_path = '2020/05/[Originals]' WHERE asset_id = :a"),
            {"f": fid, "a": hidden})
    await _requeue(settings, False)
    assert await _queued(engine, no_previews) == set()
    assert await _queued(engine, hidden) == set()


async def _unreadable(engine, aid, finished_ago, metadata_ago):
    """A failed:unreadable metadata job finished `finished_ago` days ago; metadata_at `metadata_ago` days ago (-1: none)."""
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE asset_id = :a"), {"a": aid})
        await enqueue(conn, "extract_metadata", f"asset:{aid}", aid)
        await conn.execute(
            text("UPDATE jobs SET status = 'failed', error_code = 'unreadable',"
                 " finished_at = now() - :f * interval '1 day' WHERE asset_id = :a"),
            {"a": aid, "f": finished_ago})
        await conn.execute(
            text("UPDATE assets SET metadata_at = CASE WHEN CAST(:m AS numeric) < 0 THEN NULL"
                 " ELSE now() - :m * interval '1 day' END WHERE id = :a"),
            {"a": aid, "m": metadata_ago})


async def test_requeue_metadata_failure_later_success_is_not_queued(settings, engine):
    healed, _, _ = await make_asset(engine, settings, "rq5-healed.jpg", jpeg())  # failed, then done (row deleted)
    still, _, _ = await make_asset(engine, settings, "rq5-still.jpg", jpeg())  # failed after the last metadata_at
    never, _, _ = await make_asset(engine, settings, "rq5-never.jpg", jpeg())  # failed, never had metadata
    await _unreadable(engine, healed, 2, 1)
    await _unreadable(engine, still, 1, 2)
    await _unreadable(engine, never, 1, -1)

    await _requeue(settings, False)
    assert ("extract_metadata", "queued") not in await _types(engine, healed)
    assert ("extract_metadata", "queued") in await _types(engine, still)
    assert ("extract_metadata", "queued") in await _types(engine, never)


async def test_requeue_human_caption_does_not_stop_ai_description(settings, engine):
    human = await _bare(engine, settings, "rq6-human.jpg")  # only a human caption
    ai = await _bare(engine, settings, "rq6-ai.jpg")  # an AI description
    async with engine.begin() as conn:
        dm_model = await _model(conn, "caption")
        uid = (await conn.execute(text("SELECT id FROM users LIMIT 1"))).scalar_one_or_none()
        if uid is None:
            uid = (await conn.execute(text(
                "INSERT INTO users (username, display_name, password_hash, role)"
                " VALUES ('rq6', 'rq6', '$argon2id$x', 'member') RETURNING id"))).scalar_one()
        await conn.execute(
            text("INSERT INTO asset_descriptions (asset_id, source, language, body, status, decided_by, decided_at)"
                 " VALUES (:a, 'human', 'en', 'my caption', 'confirmed', :u, now())"), {"a": human, "u": uid})
        await _add_description(conn, ai, dm_model)
    await _requeue(settings, False)
    assert "describe_image" in await _queued(engine, human)
    assert "describe_image" not in await _queued(engine, ai)
