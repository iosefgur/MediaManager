"""searchAssets (words and meaning) and listSimilarAssets. Synthetic data only."""

import asyncio

import pytest
from sqlalchemy import text

from backend.api.tests.aihelp import (
    EMBED_MODEL,
    FACE_MODEL,
    lit,
    make_asset,
    make_face,
    make_model,
    make_person,
    unit,
    wipe,
)

pytestmark = pytest.mark.usefixtures("clean")


@pytest.fixture
async def clean(engine):
    await wipe(engine)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM tags WHERE name LIKE 'srch%'"))
    yield
    await wipe(engine)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM tags WHERE name LIKE 'srch%'"))


def H(users, name):
    return users[name][1]


async def embed(engine, model, asset_id, vec):
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO asset_embeddings (asset_id, model_id, embedding) VALUES (:a, :m, CAST(:e AS vector))"),
                           {"a": asset_id, "m": model, "e": lit(vec)})


async def query_vec(engine, model, key, vec):
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO query_embeddings (model_id, query_key, embedding) VALUES (:m, :k, CAST(:e AS vector))"),
                           {"m": model, "k": key, "e": lit(vec)})


async def search(client, users, query, **extra):
    r = await client.post("/search", headers=H(users, "ann"), json={"query": query, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def by_id(result):
    return {i["asset"]["id"]: i["matched"] for i in result["items"]}


async def test_text_matches_tags_people_places_descriptions_files(client, users, engine):
    zebra = await make_asset(engine, "zebra-crossing.jpg")
    tagged = await make_asset(engine, "plain1.jpg")
    named = await make_asset(engine, "plain2.jpg")
    described = await make_asset(engine, "plain3.jpg")
    placed = await make_asset(engine, "plain4.jpg")
    hidden = await make_asset(engine, "zebra-hidden.jpg", in_originals=True)
    other = await make_asset(engine, "plain5.jpg")
    fm = await make_model(engine, "face", FACE_MODEL)
    p = await make_person(engine, "Zebra Quark", users["ann"][0])
    await make_face(engine, named, fm, unit(512, (0, 1.0)), person=p, status="confirmed", user_id=users["ann"][0])
    await make_face(engine, other, fm, unit(512, (1, 1.0)), person=p, status="suggested", match=0.9)  # not confirmed
    async with engine.begin() as conn:
        tag = (await conn.execute(text("INSERT INTO tags (name) VALUES ('srch-zebra') RETURNING id"))).scalar_one()
        await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (:a, :t, 'rule', 'auto')"), {"a": tagged, "t": tag})
        await conn.execute(text("INSERT INTO asset_descriptions (asset_id, source, language, body, status, decided_by, decided_at)"
                                " VALUES (:a, 'human', 'en', 'A ZEBRA at the water', 'confirmed', :u, now())"), {"a": described, "u": users["ann"][0]})
        country = (await conn.execute(text("INSERT INTO places (kind, name, lat, lon, created_by) VALUES ('custom', 'Zebraland', 1, 1, :u) RETURNING id"), {"u": users["ann"][0]})).scalar_one()
        town = (await conn.execute(text("INSERT INTO places (kind, name, parent_id, lat, lon, created_by) VALUES ('custom', 'Smalltown', :p, 1, 1, :u) RETURNING id"), {"p": country, "u": users["ann"][0]})).scalar_one()
        await conn.execute(text("INSERT INTO asset_locations (asset_id, source, place_id, status, decided_by, decided_at)"
                                " VALUES (:a, 'human', :p, 'confirmed', :u, now())"), {"p": town, "a": placed, "u": users["ann"][0]})
    try:
        r = await search(client, users, "ZEBRA")
        # "Zebra Quark" has a confirmed face, so "zebra" reads as a name: names only, nothing embedded
        assert r["semantic_status"] == "not_needed" and r["other_words"] == ""
        found = by_id(r)
        assert found == {zebra: ["file_name"], tagged: ["tag"], described: ["description"], placed: ["place"],
                         named: ["person"]}
        assert [i["asset"]["id"] for i in r["items"]][0] == named  # photos of the person come first
        assert hidden not in found and other not in found
        # the order: people and tags before places and file names
        order = [i["asset"]["id"] for i in r["items"]]
        assert order.index(tagged) < order.index(placed) < order.index(zebra)
        assert (await search(client, users, "quark zebra"))["items"][0]["asset"]["id"] == named
        assert by_id(await search(client, users, "zebra", limit=2)).keys() <= found.keys() and len(by_id(await search(client, users, "zebra", limit=2))) == 2
        assert (await search(client, users, "100%_x"))["items"] == []  # LIKE characters are plain text
        assert (await client.post("/search", headers=H(users, "ann"), json={"query": ""})).status_code == 422
        assert (await client.post("/search", headers=H(users, "ann"), json={"query": "\u05b0"})).status_code == 422
        # the filter applies
        filtered = await search(client, users, "zebra", filter={"tag_ids": [tag]})
        assert list(by_id(filtered)) == [tagged]
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL session_replication_role = replica"))
            await conn.execute(text("DELETE FROM asset_locations WHERE asset_id = :a"), {"a": placed})
            await conn.execute(text("DELETE FROM places WHERE name IN ('Smalltown', 'Zebraland')"))
            await conn.execute(text("DELETE FROM asset_descriptions"))


async def test_hebrew_names_and_points_match(client, users, engine):
    a = await make_asset(engine, "x.jpg")
    async with engine.begin() as conn:
        t = (await conn.execute(text("INSERT INTO tags (name) VALUES ('srch שָׁלוֹם') RETURNING id"))).scalar_one()
        await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (:a, :t, 'rule', 'auto')"), {"a": a, "t": t})
    assert list(by_id(await search(client, users, "שלום"))) == [a]


async def test_meaning_uses_cached_query_and_ranks(client, users, engine):
    em = await make_model(engine, "embedding", EMBED_MODEL)
    near = await make_asset(engine, "n.jpg")
    mid = await make_asset(engine, "m.jpg")
    far = await make_asset(engine, "f.jpg")
    hidden = await make_asset(engine, "h.jpg", in_originals=True)
    await embed(engine, em, near, unit(768, (0, 1.0)))
    await embed(engine, em, mid, unit(768, (0, 1.0), (1, 1.0)))
    await embed(engine, em, far, unit(768, (5, 1.0)))
    await embed(engine, em, hidden, unit(768, (0, 1.0)))
    # no stored query and no worker: words only
    r = await search(client, users, "Sunset Beach")
    assert (r["semantic_status"], r["items"]) == ("worker_offline", [])
    await query_vec(engine, em, "sunset beach", unit(768, (0, 1.0)))
    r = await search(client, users, "Sunset Beach")  # the same key
    assert r["semantic_status"] == "used"
    assert [i["asset"]["id"] for i in r["items"]] == [near, mid]  # far (similarity 0) is under the cut-off
    assert all(i["matched"] == ["meaning"] for i in r["items"]) and hidden not in by_id(r)
    assert (r["total"], r["total_is_minimum"], r["weak_count"]) == (2, False, 0)
    assert len((await search(client, users, "sunset beach", limit=2))["items"]) == 2
    # a text match on the same photo adds to its score and lists both
    async with engine.begin() as conn:
        t = (await conn.execute(text("INSERT INTO tags (name) VALUES ('srch sunset beach') RETURNING id"))).scalar_one()
        await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (:a, :t, 'rule', 'auto')"), {"a": far, "t": t})
    r = await search(client, users, "sunset beach")
    # found by text, so never cut; its similarity (0) adds nothing, and it is not marked as meaning
    assert r["items"][0]["asset"]["id"] == far and r["items"][0]["matched"] == ["tag"]
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM query_embeddings"))).scalar_one() == 1


async def test_waits_for_the_worker_up_to_three_seconds(client, users, engine, monkeypatch):
    import backend.api.search as search_module

    em = await make_model(engine, "embedding", EMBED_MODEL)
    a = await make_asset(engine, "a.jpg")
    await embed(engine, em, a, unit(768, (0, 1.0)))
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO workers (name, token_hash, last_seen_at, job_types, created_by)"
                                " VALUES ('pc', :h, now(), ARRAY['embed_text'], :u)"), {"h": b"\2" * 32, "u": users["root"][0]})
    monkeypatch.setattr(search_module, "_WAIT_SECONDS", 0.6)
    r = await search(client, users, "a quiet lake")
    assert r["semantic_status"] == "timeout"
    async with engine.connect() as conn:
        job = (await conn.execute(text("SELECT payload, asset_id, status FROM jobs WHERE job_type = 'embed_text'"))).one()
    assert job.payload == {"text": "a quiet lake"} and job.asset_id is None and job.status == "queued"

    async def answer():
        await asyncio.sleep(0.3)
        await query_vec(engine, em, "a calm lake", unit(768, (0, 1.0)))

    monkeypatch.setattr(search_module, "_WAIT_SECONDS", 3.0)
    task = asyncio.create_task(answer())
    r = await search(client, users, "a calm lake")
    await task
    assert r["semantic_status"] == "used" and [i["asset"]["id"] for i in r["items"]] == [a]
    # a worker that cannot embed text does not count
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE workers SET job_types = ARRAY['detect_faces']"))
    assert (await search(client, users, "another one"))["semantic_status"] == "worker_offline"


async def test_similar_assets(client, users, engine):
    em = await make_model(engine, "embedding", EMBED_MODEL)
    a, b, c, hidden, lone = [await make_asset(engine, f"{n}.jpg", in_originals=n == "h") for n in ("a", "b", "c", "h", "l")]
    for asset_id, vec in ((a, unit(768, (0, 1.0))), (b, unit(768, (0, 1.0), (1, 0.3))), (c, unit(768, (1, 1.0))), (hidden, unit(768, (0, 1.0)))):
        await embed(engine, em, asset_id, vec)
    ann = H(users, "ann")
    r = await client.get(f"/assets/{a}/similar", headers=ann)
    assert r.status_code == 200 and r.json()["next_cursor"] is None
    assert [x["id"] for x in r.json()["items"]] == [b, c]  # not itself, not the hidden photo
    assert [x["id"] for x in (await client.get(f"/assets/{a}/similar", headers=ann, params={"limit": 1})).json()["items"]] == [b]
    assert (await client.get(f"/assets/{lone}/similar", headers=ann)).json()["items"] == []  # no embedding yet
    assert (await client.get(f"/assets/{hidden}/similar", headers=ann)).status_code == 404
    assert (await client.get("/assets/999999/similar", headers=ann)).status_code == 404
