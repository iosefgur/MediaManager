"""Storing worker results: faces again, embeddings, groups. Synthetic data only."""

import pytest
from sqlalchemy import text

from backend.ai.store import (
    check_clusters,
    match_faces,
    store_clusters,
    store_detect_faces,
    store_embed_image,
    store_embed_text,
)
from backend.ai.tests.helpers import (
    face_model,
    face_row,
    make_asset,
    make_face,
    make_person,
    make_user,
    new_seed,
    rand_vec,
    sample_faces,
    search_model,
)
from backend.ai.vectors import ResultInvalid, iou


def face(box, vec, score=0.9):
    x, y, w, h = box
    return {"box": {"x": x, "y": y, "w": w, "h": h}, "detection_score": score, "embedding": vec}


def test_iou():
    assert iou((0, 0, 1, 1), (0, 0, 1, 1)) == pytest.approx(1)
    assert iou((0, 0, 0.5, 0.5), (0.5, 0.5, 0.5, 0.5)) == 0
    assert iou((0, 0, 0.5, 1), (0.25, 0, 0.5, 1)) == pytest.approx(1 / 3)


def test_match_best_overlap_first():
    old = [(1, (0.0, 0.0, 0.4, 0.4)), (2, (0.1, 0.0, 0.4, 0.4))]
    new = [(0.1, 0.0, 0.4, 0.4)]  # fits face 2 exactly
    assert match_faces(old, new) == {0: 2}
    assert match_faces(old, [(0.7, 0.7, 0.2, 0.2)]) == {}
    assert match_faces(old, [(0.0, 0.0, 0.4, 0.4), (0.1, 0.0, 0.4, 0.4)]) == {0: 1, 1: 2}


async def test_faces_again_keeps_decisions(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        user = await make_user(conn)
        person = await make_person(conn, user)
        asset = await make_asset(conn)
        s = new_seed()
        named = await make_face(conn, asset, model, rand_vec(s), box=(0.1, 0.1, 0.2, 0.2),
                                person_id=person, status="confirmed", user_id=user)
        plain = await make_face(conn, asset, model, rand_vec(s + 1), box=(0.5, 0.1, 0.2, 0.2))
        gone = await make_face(conn, asset, model, rand_vec(s + 2), box=(0.1, 0.6, 0.2, 0.2))
        rejected = await make_face(conn, asset, model, rand_vec(s + 3), box=(0.6, 0.6, 0.2, 0.2))
        other = await make_person(conn, user)
        await conn.execute(
            text("INSERT INTO face_rejections (face_id, person_id, decided_by) VALUES (:f, :p, :u)"),
            {"f": rejected, "p": other, "u": user},
        )
        ignored = await make_face(conn, asset, model, rand_vec(s + 4), box=(0.8, 0.0, 0.1, 0.1),
                                  status="ignored", user_id=user)
        before = await face_row(conn, named)

        new_vec = rand_vec(s + 10)
        result = await store_detect_faces(conn, asset, model, [
            face((0.11, 0.1, 0.2, 0.2), new_vec, 0.8),      # the named face, moved a little
            face((0.5, 0.1, 0.2, 0.2), rand_vec(s + 11)),   # the plain face
            face((0.3, 0.3, 0.1, 0.1), rand_vec(s + 12)),   # a new face
        ])
        assert (result.updated, result.inserted, result.deleted) == (2, 1, 1)

        after = await face_row(conn, named)
        assert (after["person_id"], after["person_status"], after["decided_by"]) == (
            person, "confirmed", user)
        assert after["x"] == pytest.approx(0.11) and after["revision"] > before["revision"]
        emb = (await conn.execute(text("SELECT embedding::text FROM faces WHERE id = :f"), {"f": named})).scalar_one()
        assert float(emb.strip("[]").split(",")[0]) == pytest.approx(new_vec[0], abs=1e-6)
        assert await face_row(conn, plain) is not None
        assert await face_row(conn, gone) is None  # undecided, not matched, no rejection
        assert await face_row(conn, rejected) is not None  # a rejection is a human decision
        assert await face_row(conn, ignored) is not None
        count = (await conn.execute(text("SELECT count(*) FROM faces WHERE asset_id = :a"), {"a": asset})).scalar_one()
        assert count == 5


async def test_no_faces_is_a_result(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        user = await make_user(conn)
        asset = await make_asset(conn)
        s = new_seed()
        await make_face(conn, asset, model, rand_vec(s))
        kept = await make_face(conn, asset, model, rand_vec(s + 1), status="ignored", user_id=user)
        result = await store_detect_faces(conn, asset, model, [])
        assert result.deleted == 1
        assert [r for r in (await conn.execute(text("SELECT id FROM faces WHERE asset_id = :a"), {"a": asset})).scalars()] == [kept]


@pytest.mark.parametrize(
    "bad",
    [
        face((0.1, 0.1, 0.2, 0.2), [0.5] * 512),  # not unit length
        face((0.1, 0.1, 0.2, 0.2), rand_vec(5)[:511]),
        face((0.9, 0.1, 0.2, 0.2), rand_vec(5)),  # outside the image
        face((0.1, 0.1, 0.0, 0.2), rand_vec(5)),
        face((0.1, 0.1, 0.2, 0.2), rand_vec(5), score=1.5),
        {"box": {"x": 0, "y": 0, "w": 0.1, "h": 0.1}},
    ],
)
async def test_invalid_faces_store_nothing(engine, bad):
    async with engine.begin() as conn:
        model = await face_model(conn)
        asset = await make_asset(conn)
        keep = await make_face(conn, asset, model, rand_vec(new_seed()))
        with pytest.raises(ResultInvalid):
            await store_detect_faces(conn, asset, model, [face((0.5, 0.5, 0.1, 0.1), rand_vec(7)), bad])
        assert await face_row(conn, keep) is not None
        n = (await conn.execute(text("SELECT count(*) FROM faces WHERE asset_id = :a"), {"a": asset})).scalar_one()
        assert n == 1


async def test_box_is_cut_at_the_edge(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        asset = await make_asset(conn)
        await store_detect_faces(conn, asset, model, [face((0.9, 0.9, 0.1005, 0.1005), rand_vec(9))])
        w = (await conn.execute(text("SELECT x + w FROM faces WHERE asset_id = :a"), {"a": asset})).scalar_one()
        assert w <= 1.0 + 1e-6


async def test_suggest_job_only_when_useful(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        user = await make_user(conn)
        person = await make_person(conn, user)
        await sample_faces(conn, user, person, rand_vec(new_seed()), model)  # somebody is confirmed
        visible = await make_asset(conn)
        hidden = await make_asset(conn, hidden=True)
        res = await store_detect_faces(conn, visible, model, [face((0.1, 0.1, 0.2, 0.2), rand_vec(new_seed()))])
        assert res.suggest_queued
        res_h = await store_detect_faces(conn, hidden, model, [face((0.1, 0.1, 0.2, 0.2), rand_vec(new_seed()))])
        assert not res_h.suggest_queued
        empty = await make_asset(conn)
        assert not (await store_detect_faces(conn, empty, model, [])).suggest_queued
        keys = set((await conn.execute(text("SELECT dedupe_key FROM jobs WHERE job_type = 'suggest_people'"))).scalars())
        assert f"asset:{visible}" in keys and f"asset:{hidden}" not in keys and f"asset:{empty}" not in keys


async def test_embeddings_upsert(engine):
    async with engine.begin() as conn:
        model = await search_model(conn)
        asset = await make_asset(conn)
        a, b = rand_vec(new_seed(), 768), rand_vec(new_seed(), 768)
        await store_embed_image(conn, asset, model, a)
        await store_embed_image(conn, asset, model, b)
        n, first = (await conn.execute(
            text("SELECT count(*), max(embedding::text) FROM asset_embeddings WHERE asset_id = :a AND model_id = :m"),
            {"a": asset, "m": model})).one()
        assert n == 1 and float(first.strip("[]").split(",")[0]) == pytest.approx(b[0], abs=1e-6)

        await store_embed_text(conn, model, "a beach", a)
        await store_embed_text(conn, model, "a beach", b)
        n = (await conn.execute(
            text("SELECT count(*) FROM query_embeddings WHERE model_id = :m AND query_key = 'a beach'"),
            {"m": model})).scalar_one()
        assert n == 1
        with pytest.raises(ResultInvalid):
            await store_embed_image(conn, asset, model, rand_vec(1, 512))
        with pytest.raises(ResultInvalid):
            await store_embed_text(conn, model, "x" * 501, a)
        with pytest.raises(ResultInvalid):
            await store_embed_text(conn, model, "", a)
        with pytest.raises(ResultInvalid):
            await store_embed_image(conn, asset, model, [float("nan")] * 768)


def test_check_clusters():
    assert check_clusters([[1, 2], [3, 4, 5]]) == [[1, 2], [3, 4, 5]]
    for bad in ([[1]], [[1, 2], [2, 3]], [[1, 1]], "x", [[1, "a"]], [[0, 1]]):
        with pytest.raises(ResultInvalid):
            check_clusters(bad)


async def test_clusters_replace_and_filter(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        user = await make_user(conn)
        s = new_seed()
        ids = []
        for i in range(7):
            asset = await make_asset(conn, hidden=(i == 6))
            ids.append(await make_face(conn, asset, model, rand_vec(s + i)))
        decided = await make_face(conn, await make_asset(conn), model, rand_vec(s + 20), status="ignored", user_id=user)
        before = {i: (await face_row(conn, i))["revision"] for i in ids}

        n = await store_clusters(conn, model, [[ids[0], ids[1], ids[2]], [ids[3], decided], [ids[4], ids[5]], [ids[6], ids[5] + 1000]])
        assert n == 2  # [3, decided] and [6 hidden, nonexistent] lose a member and are dropped
        rows = {i: await face_row(conn, i) for i in ids}
        assert len({rows[i]["cluster_id"] for i in ids[:3]}) == 1 and rows[ids[0]]["cluster_id"] is not None
        assert rows[ids[4]]["cluster_id"] == rows[ids[5]]["cluster_id"] != rows[ids[0]]["cluster_id"]
        assert rows[ids[3]]["cluster_id"] is None and rows[ids[6]]["cluster_id"] is None
        assert (await face_row(conn, decided))["cluster_id"] is None
        assert all(rows[i]["revision"] == before[i] for i in ids)  # regrouping is not a face change

        n = await store_clusters(conn, model, [[ids[0], ids[3]]])  # replaces the earlier groups
        assert n == 1
        assert (await face_row(conn, ids[1]))["cluster_id"] is None
        assert (await conn.execute(text("SELECT count(*) FROM face_clusters"))).scalar_one() == 1
        assert await store_clusters(conn, model, []) == 0
        assert (await conn.execute(text("SELECT count(*) FROM face_clusters"))).scalar_one() == 0


async def test_clusters_reject_double_membership(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        with pytest.raises(ResultInvalid):
            await store_clusters(conn, model, [[1, 2], [2, 3]])


async def test_photos_of_a_removed_source_get_no_suggest_job(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        user = await make_user(conn)
        person = await make_person(conn, user)
        await sample_faces(conn, user, person, rand_vec(new_seed()), model)
        asset = await make_asset(conn)
        await conn.execute(text("UPDATE sources SET removed_at = now() WHERE id = 1"))
        res = await store_detect_faces(conn, asset, model, [face((0.1, 0.1, 0.2, 0.2), rand_vec(new_seed()))])
        assert not res.suggest_queued
        await conn.execute(text("UPDATE sources SET removed_at = NULL WHERE id = 1"))
        res = await store_detect_faces(conn, asset, model, [face((0.1, 0.1, 0.2, 0.2), rand_vec(new_seed()))])
        assert res.suggest_queued


async def test_videos_get_no_ai_results(engine):
    """Videos get no faces, embeddings or AI jobs: the store refuses, the database triggers back it up."""
    from sqlalchemy.exc import DBAPIError

    async with engine.begin() as conn:
        fmodel = await face_model(conn)
        smodel = await search_model(conn)
        video = await make_asset(conn, video=True)
        image = await make_asset(conn)
        with pytest.raises(ResultInvalid):
            await store_detect_faces(conn, video, fmodel, [face((0.1, 0.1, 0.2, 0.2), rand_vec(new_seed()))])
        with pytest.raises(ResultInvalid):
            await store_embed_image(conn, video, smodel, rand_vec(new_seed(), 768))
        for table in ("faces", "asset_embeddings"):
            n = (await conn.execute(text(f"SELECT count(*) FROM {table} WHERE asset_id = :a"), {"a": video})).scalar_one()
            assert n == 0
        # images still work
        result = await store_detect_faces(conn, image, fmodel, [face((0.1, 0.1, 0.2, 0.2), rand_vec(new_seed()))])
        assert result.inserted == 1

    # the safety net: a job for a video is aborted by the database
    from backend.core.jobs import enqueue

    async with engine.connect() as conn:
        trans = await conn.begin()
        video = await make_asset(conn, video=True)
        with pytest.raises(DBAPIError):
            await enqueue(conn, "detect_faces", f"asset:{video}", video)
        await trans.rollback()


async def test_photos_outside_the_source_scope_are_hidden_for_ai(engine):
    """0021: a photo whose files are all in out-of-scope folders is hidden; widening shows it again."""
    from backend.ai.store import hidden_sql

    async with engine.begin() as conn:
        model = await face_model(conn)
        user = await make_user(conn)
        person = await make_person(conn, user)
        await sample_faces(conn, user, person, rand_vec(new_seed()), model)
        shown = await make_asset(conn)  # file in the source root
        gone = await make_asset(conn)
        # a second file of `shown` in an in-scope year folder keeps it visible
        root = (await conn.execute(text("SELECT id, relative_path FROM folders WHERE parent_id IS NULL"))).one()
        year = (await conn.execute(
            text("INSERT INTO folders (parent_id, parent_path, name) VALUES (:p, :pp, '2015') RETURNING id"),
            {"p": root.id, "pp": root.relative_path})).scalar_one()
        await conn.execute(
            text("INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
                 " SELECT :a, f.id, f.relative_path, 'copy.jpg', 5, 1 FROM folders f WHERE f.id = :f"),
            {"a": shown, "f": year})

        async def hidden(a):
            return (await conn.execute(text(f"SELECT {hidden_sql(':a')}"), {"a": a})).scalar_one()

        assert not await hidden(shown) and not await hidden(gone)
        await conn.execute(text("UPDATE sources SET scope = 'year_folders', first_year = 2000 WHERE id = 1"))
        assert not await hidden(shown)  # the copy in 2015 is in scope
        assert await hidden(gone)       # only a root file: out of scope
        res = await store_detect_faces(conn, gone, model, [face((0.1, 0.1, 0.2, 0.2), rand_vec(new_seed()))])
        assert not res.suggest_queued
        await conn.execute(text("UPDATE sources SET scope = 'year_folders', first_year = 2020 WHERE id = 1"))
        assert await hidden(shown)      # 2015 is now before the first year
        await conn.execute(text("UPDATE sources SET scope = 'everything', first_year = NULL WHERE id = 1"))
        assert not await hidden(shown) and not await hidden(gone)
