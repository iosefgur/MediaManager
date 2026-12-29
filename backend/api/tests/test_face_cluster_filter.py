"""AssetFilter.face_cluster_id (docs/openapi.yaml). Synthetic data only."""

import pytest
from sqlalchemy import text

from backend.api.tests.aihelp import FACE_MODEL, make_asset, make_cluster, make_face, make_model, unit, wipe

pytestmark = pytest.mark.usefixtures("clean")


@pytest.fixture
async def clean(engine):
    await wipe(engine)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM tags WHERE name LIKE 'fcf%'"))
    async with engine.connect() as conn:
        before = set((await conn.execute(text("SELECT id FROM assets"))).scalars())
        folders_before = set((await conn.execute(text("SELECT id FROM folders"))).scalars())
    yield
    await wipe(engine)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM tags WHERE name LIKE 'fcf%'"))
        await conn.execute(text("DELETE FROM saved_views WHERE name LIKE 'fcf%'"))
        new = [i for i in (await conn.execute(text("SELECT id FROM assets"))).scalars() if i not in before]
        await conn.execute(text("DELETE FROM asset_files WHERE asset_id = ANY(CAST(:i AS bigint[]))"), {"i": new})
        await conn.execute(text("DELETE FROM assets WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": new})
        gone = [i for i in (await conn.execute(text("SELECT id FROM folders ORDER BY id DESC"))).scalars() if i not in folders_before]
        for fid in gone:  # children have higher IDs, so they go first
            await conn.execute(text("DELETE FROM folders WHERE id = :i"), {"i": fid})


def H(users, name):
    return users[name][1]


async def query(client, users, flt, **extra):
    r = await client.post("/assets/query", headers=H(users, "ann"), json={"filter": flt, **extra})
    return r


def ids(r):
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


async def world(engine, users):
    fm = await make_model(engine, "face", FACE_MODEL)
    c = await make_cluster(engine, fm)
    other = await make_cluster(engine, fm)
    a = [await make_asset(engine, f"f{i}.jpg") for i in range(4)]
    hidden = await make_asset(engine, "h.jpg", in_originals=True)
    await make_face(engine, a[0], fm, unit(512, (0, 1.0)), cluster=c)
    await make_face(engine, a[0], fm, unit(512, (1, 1.0)), cluster=c)  # two faces, one photo
    await make_face(engine, a[1], fm, unit(512, (2, 1.0)), cluster=c)
    await make_face(engine, a[2], fm, unit(512, (3, 1.0)), cluster=c, status="ignored", user_id=users["ann"][0])
    await make_face(engine, a[3], fm, unit(512, (4, 1.0)), cluster=other)
    await make_face(engine, hidden, fm, unit(512, (5, 1.0)), cluster=c)
    return fm, c, other, a, hidden


async def test_match_decided_and_hidden_left_out_once_per_photo(client, users, engine):
    _, c, other, a, hidden = await world(engine, users)
    got = ids(await query(client, users, {"face_cluster_id": c}))
    assert sorted(got) == sorted([a[0], a[1]])  # a[2] is decided, hidden is an [Originals] copy
    assert ids(await query(client, users, {"face_cluster_id": other})) == [a[3]]
    # combined with another condition
    assert ids(await query(client, users, {"face_cluster_id": c, "favourite": True})) == []
    assert ids(await query(client, users, {"face_cluster_id": c, "taken_from": "2012-01-01"})) != []


async def test_sort_and_paging(client, users, engine):
    _, c, _, a, _ = await world(engine, users)
    p1 = await query(client, users, {"face_cluster_id": c}, limit=1, sort="added_desc")
    first = ids(p1)
    cur = p1.json()["next_cursor"]
    assert cur
    p2 = await query(client, users, {"face_cluster_id": c}, limit=1, sort="added_desc", cursor=cur)
    assert sorted(first + ids(p2)) == sorted([a[0], a[1]]) and p2.json()["next_cursor"] is None


async def test_group_replaced_between_pages_is_404(client, users, engine):
    _, c, _, _, _ = await world(engine, users)
    p1 = await query(client, users, {"face_cluster_id": c}, limit=1)
    cur = p1.json()["next_cursor"]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM face_clusters WHERE id = :c"), {"c": c})
    r = await query(client, users, {"face_cluster_id": c}, limit=1, cursor=cur)
    assert (r.status_code, r.json()["code"]) == (404, "not_found")
    assert (await query(client, users, {"face_cluster_id": 999999})).status_code == 404


async def test_group_of_an_old_model_is_404(client, users, engine):
    old = await make_model(engine, "face", ("local", "old", "1"), active=False)
    await make_model(engine, "face", FACE_MODEL)
    c = await make_cluster(engine, old)
    assert (await query(client, users, {"face_cluster_id": c})).status_code == 404


async def test_all_faces_decided_matches_nothing(client, users, engine):
    fm = await make_model(engine, "face", FACE_MODEL)
    c = await make_cluster(engine, fm)
    a = await make_asset(engine, "d.jpg")
    await make_face(engine, a, fm, unit(512, (0, 1.0)), cluster=c, status="ignored", user_id=users["ann"][0])
    assert ids(await query(client, users, {"face_cluster_id": c})) == []


async def test_timeline_and_search(client, users, engine):
    _, c, _, a, _ = await world(engine, users)
    r = await client.post("/assets/timeline", headers=H(users, "ann"),
                          json={"filter": {"face_cluster_id": c}, "group_by": "year"})
    assert r.status_code == 200 and sum(x["count"] for x in r.json()["buckets"]) == 2
    async with engine.begin() as conn:
        t = (await conn.execute(text("INSERT INTO tags (name) VALUES ('fcf tag') RETURNING id"))).scalar_one()
        for x in (a[0], a[3]):
            await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (:a, :t, 'rule', 'auto')"), {"a": x, "t": t})
    r = await client.post("/search", headers=H(users, "ann"), json={"query": "fcf tag", "filter": {"face_cluster_id": c}})
    assert r.status_code == 200 and [i["asset"]["id"] for i in r.json()["items"]] == [a[0]]
    r = await client.post("/search", headers=H(users, "ann"), json={"query": "fcf tag", "filter": {"face_cluster_id": 999999}})
    assert r.status_code == 404


async def test_selection_dry_run_and_regroup_404(client, users, engine):
    _, c, _, a, _ = await world(engine, users)
    async with engine.begin() as conn:
        t = (await conn.execute(text("INSERT INTO tags (name) VALUES ('fcf sel') RETURNING id"))).scalar_one()
    h = H(users, "ann")
    body = {"selection": {"filter": {"face_cluster_id": c}}, "add_tag_ids": [t], "dry_run": True}
    r = await client.post("/assets/bulk-tags", headers=h, json=body)
    assert r.status_code == 200 and r.json()["matched"] == 2
    body["dry_run"] = False
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM face_clusters WHERE id = :c"), {"c": c})
    r = await client.post("/assets/bulk-tags", headers=h, json=body)
    assert r.status_code == 404
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM asset_tags WHERE tag_id = :t"), {"t": t})).scalar_one() == 0


async def test_saved_view_cannot_keep_it(client, users, engine):
    _, c, _, _, _ = await world(engine, users)
    h = H(users, "ann")
    r = await client.post("/saved-views", headers=h, json={"name": "fcf", "filter": {"face_cluster_id": c}})
    assert (r.status_code, r.json()["code"]) == (422, "validation_failed")
    v = (await client.post("/saved-views", headers=h, json={"name": "fcf ok", "filter": {}})).json()
    r = await client.patch(f"/saved-views/{v['id']}", headers=h,
                           json={"filter": {"face_cluster_id": c}, "revision": v["revision"]})
    assert (r.status_code, r.json()["code"]) == (422, "validation_failed")


async def test_faces_count_no_change_and_plan_uses_index(client, users, engine):
    _, c, _, _, _ = await world(engine, users)
    async with engine.connect() as conn:
        before = (await conn.execute(text("SELECT count(*), count(person_id), count(decided_by) FROM faces"))).one()
    await query(client, users, {"face_cluster_id": c})
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*), count(person_id), count(decided_by) FROM faces"))).one() == before
    async with engine.connect() as conn:
        await conn.execution_options(isolation_level="AUTOCOMMIT")
        await conn.execute(text("ANALYZE faces"))
        await conn.execute(text("ANALYZE assets"))
    async with engine.connect() as conn:
        await conn.execute(text("SET LOCAL enable_seqscan = off"))
        # tiny table: faces_asset and faces_cluster tie; hide the rival (rolled back with the connection)
        await conn.execute(text("DROP INDEX faces_asset"))
        plan ="\n".join(r[0] for r in await conn.execute(text(
            "EXPLAIN SELECT a.id FROM assets a WHERE EXISTS (SELECT 1 FROM faces f WHERE f.cluster_id = :c"
            " AND f.asset_id = a.id AND f.decided_by IS NULL)"), {"c": c}))
    assert "faces_cluster" in plan, plan
