"""The People query (`_PERSON_SQL`) gives exactly the rows of the earlier correlated-subquery form
(without its video columns, which the earlier form does not have; test_video_people*.py checks those)."""

import pytest
from sqlalchemy import text

from backend.api.people import _ACTIVE_FACE_MODEL, _PERSON_SQL, _listed
from backend.api.tests.aihelp import FACE_MODEL, make_asset, make_face, make_model, make_person, unit, wipe
from backend.core.visibility import visible_file

pytestmark = pytest.mark.usefixtures("clean")

OLD_PERSON_SQL = f"""
WITH RECURSIVE grp(root, id) AS (
  SELECT p.id, p.id FROM persons p
  WHERE (CAST(:pid AS bigint) IS NULL AND p.merged_into_id IS NULL) OR p.id = CAST(:pid AS bigint)
  UNION ALL
  SELECT g.root, c.id FROM grp g JOIN persons c ON c.merged_into_id = g.id),
photo_counts AS (
  SELECT g.root, count(DISTINCT f.asset_id) AS n
  FROM grp g JOIN faces f ON f.person_id = g.id AND f.person_status = 'confirmed'
  WHERE EXISTS (SELECT 1 FROM asset_files pf WHERE pf.asset_id = f.asset_id
                AND pf.status = 'present' AND {visible_file('pf')})
  GROUP BY g.root)
SELECT p.id, p.name, p.revision, p.merged_into_id,
  coalesce(p.cover_face_id, (
    SELECT cf.id FROM faces cf JOIN assets ca ON ca.id = cf.asset_id
    WHERE cf.person_id = p.id AND cf.person_status = 'confirmed' AND cf.model_id = {_ACTIVE_FACE_MODEL}
      AND {_listed('ca')}
    ORDER BY cf.detection_score DESC, cf.id LIMIT 1)) AS cover_face_id,
  (SELECT count(*) FROM faces f JOIN assets a ON a.id = f.asset_id
    WHERE f.person_id = p.id AND f.person_status = 'confirmed' AND f.model_id = {_ACTIVE_FACE_MODEL}
      AND {_listed('a')}) AS confirmed_count,
  (SELECT count(*) FROM faces f JOIN assets a ON a.id = f.asset_id
    WHERE f.person_id = p.id AND f.person_status = 'suggested' AND f.model_id = {_ACTIVE_FACE_MODEL}
      AND {_listed('a')}) AS suggested_count,
  coalesce((SELECT n FROM photo_counts WHERE root = p.id), 0) AS photo_count
FROM persons p
"""


@pytest.fixture
async def clean(engine):
    await wipe(engine)
    yield
    await wipe(engine)


async def rows(conn, sql, pid):
    where = " WHERE p.merged_into_id IS NULL" if pid is None else " WHERE p.id = :id"
    got = await conn.execute(text(sql + where + " ORDER BY p.id"), {"pid": pid, "id": pid})
    out = [dict(r) for r in got.mappings()]
    if sql is _PERSON_SQL:  # the video columns are new (0020); here there are no videos
        assert all(r.pop("video_count") == 0 and r.pop("probable_video_count") == 0 for r in out)
    return out


async def test_new_query_equals_old(engine, users):
    try:
        await _compare(engine, users)
    finally:  # the test database is shared by the session: leave no extra source behind
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL session_replication_role = replica"))
            await conn.execute(text("DELETE FROM asset_files WHERE source_id IN (SELECT id FROM sources WHERE name = 'rm')"))
            await conn.execute(text("DELETE FROM folders WHERE source_id IN (SELECT id FROM sources WHERE name = 'rm')"))
            await conn.execute(text("DELETE FROM sources WHERE name = 'rm'"))


async def _compare(engine, users):
    uid = users["ann"][0]
    fm = await make_model(engine, "face", FACE_MODEL)
    other = await make_model(engine, "face", ("local", "other", "x"), active=False)
    v = unit(512, (0, 1.0))

    async def face(a, person, status, score=0.9, model=fm):
        return await make_face(engine, a, model, v, score=score, person=person, status=status, match=0.6 if status == 'suggested' else None,
                               user_id=uid if status == 'confirmed' else None)

    ids = {n: await make_person(engine, n, uid) for n in "abcdefg"}
    ok = [await make_asset(engine, f"ok{i}.jpg") for i in range(4)]
    orig = await make_asset(engine, "o.jpg", in_originals=True)
    gone = await make_asset(engine, "g.jpg")
    removed = await make_asset(engine, "r.jpg")
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE asset_files SET status = 'missing', missing_since = now() WHERE asset_id = :a"), {"a": gone})
        sid = (await conn.execute(text(
            "INSERT INTO sources (name, path, path_key, removed_at) VALUES ('rm', '/rm', '/rm', now()) RETURNING id"))).scalar_one()
        await conn.execute(text("SET LOCAL session_replication_role = replica"))
        await conn.execute(text("UPDATE asset_files SET source_id = :s WHERE asset_id = :a"), {"s": sid, "a": removed})
    await face(ok[0], ids["a"], "confirmed", 0.5)
    await face(ok[0], ids["a"], "confirmed", 0.5)  # same photo twice, tied score
    await face(ok[1], ids["a"], "suggested")
    await face(ok[1], ids["b"], "confirmed", 0.99)
    await face(ok[2], ids["c"], "confirmed", 0.4, model=other)  # not the active model
    await face(ok[2], ids["c"], "confirmed", 0.3)
    await face(ok[3], ids["d"], "confirmed")
    for hidden in (orig, gone, removed):
        await face(hidden, ids["a"], "confirmed", 0.999)
        await face(hidden, ids["a"], "suggested")
        await face(hidden, ids["f"], "confirmed")
    await face(ok[0], ids["f"], "suggested")  # suggested only
    await face(ok[1], ids["f"], "suggested", model=other)
    await face(ok[0], ids["g"], "confirmed", 0.2)  # explicit cover below
    cover = await face(ok[1], ids["g"], "confirmed", 0.1)
    await face(ok[2], None, "none")
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE persons SET cover_face_id = :c WHERE id = :g"), {"c": cover, "g": ids["g"]})
        # merged chain: c -> b -> a ; d -> a ; e is separate and empty
        await conn.execute(text("UPDATE persons SET merged_into_id = :a WHERE id = :b"), {"a": ids["a"], "b": ids["b"]})
        await conn.execute(text("UPDATE persons SET merged_into_id = :b WHERE id = :c"), {"b": ids["b"], "c": ids["c"]})
        await conn.execute(text("UPDATE persons SET merged_into_id = :a WHERE id = :d"), {"a": ids["a"], "d": ids["d"]})
    async with engine.connect() as conn:
        listed = await rows(conn, _PERSON_SQL, None)
        assert listed == await rows(conn, OLD_PERSON_SQL, None) and len(listed) == 4
        by = {r["id"]: r for r in listed}
        assert by[ids["a"]]["photo_count"] == 4 and by[ids["a"]]["confirmed_count"] == 2
        assert by[ids["f"]]["confirmed_count"] == 0 and by[ids["f"]]["suggested_count"] == 1
        assert by[ids["g"]]["cover_face_id"] == cover
        for pid in ids.values():  # one person, merged ones too
            assert await rows(conn, _PERSON_SQL, pid) == await rows(conn, OLD_PERSON_SQL, pid)
