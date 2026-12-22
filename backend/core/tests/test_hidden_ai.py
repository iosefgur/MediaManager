"""A hidden original (every file in an [Originals] folder) gets previews but no AI job."""

from sqlalchemy import text

from backend.core.tests.test_handlers import jpeg, make_asset, run_until_settled


async def test_hidden_photo_gets_no_ai_jobs(settings, engine):
    on = settings.model_copy(update={"enqueue_ai_jobs": True})
    aid, _, job = await make_asset(engine, on, "hid.jpg", None)
    hidden_dir = on.library_root / "2020" / "05" / "[Originals]"
    hidden_dir.mkdir(parents=True, exist_ok=True)
    (hidden_dir / "hid.jpg").write_bytes(jpeg())
    async with engine.begin() as conn:
        parent = (await conn.execute(text("SELECT id, relative_path FROM folders WHERE relative_path = '2020/05'"))).one()
        fid = (await conn.execute(
            text("INSERT INTO folders (parent_id, parent_path, name) VALUES (:p, :pp, '[Originals]')"
                 " ON CONFLICT (source_id, path_key) DO UPDATE SET name = folders.name RETURNING id"),
            {"p": parent.id, "pp": parent.relative_path})).scalar_one()
        await conn.execute(
            text("UPDATE asset_files SET folder_id = :f, folder_path = '2020/05/[Originals]' WHERE asset_id = :a"),
            {"f": fid, "a": aid})
    r = await run_until_settled(on, engine, job)
    assert r.status == "done"
    async with engine.connect() as conn:
        types = set((await conn.execute(text("SELECT job_type FROM jobs WHERE asset_id = :i"), {"i": aid})).scalars())
    assert not types & {"detect_faces", "embed_image", "describe_image"}
    assert (hidden_dir / "hid.jpg").exists()
