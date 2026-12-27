"""Source scope (0021, docs/architecture.md "Sources", Scope): previewSourceScope, updateSource with a new
scope, the folders of files out of scope, and what each change queues and records. Synthetic data only.

Library: a source made for these tests (scope everything), folders 2015,
2002-2003, Family; photos i1 (2015), i2 (Family), i3 (2002-2003), a photo r1 directly in the source
folder, and a video v1 (Family).
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from backend.api.tests.test_assets import asset, folder
from backend.api.tests.video_world import video_asset


@pytest.fixture(scope="module")
async def world(engine, users):
    out: dict = {}
    async with engine.begin() as conn:
        # a source of its own, so rows other tests leave in source 1 do not count here
        sid = (await conn.execute(text(
            "INSERT INTO sources (name, path, path_key) VALUES ('scope test', '/scope-test', '/scope-test') RETURNING id"))).scalar_one()
        out["sid"] = sid
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL AND source_id = :s"), {"s": sid})).scalar_one()
        out["root"] = root
        for name in ("2015", "2002-2003", "Family"):
            out[name] = await folder(conn, root, name)
        out["i1"], _ = await asset(conn, out["2015"], "scope i1.jpg")
        out["i2"], _ = await asset(conn, out["Family"], "scope i2.jpg")
        out["i3"], _ = await asset(conn, out["2002-2003"], "scope i3.jpg")
        out["r1"], _ = await asset(conn, root, "scope r1.jpg")
        out["v1"], _ = await video_asset(conn, out["Family"], "scope v1.mp4")
    yield out
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL session_replication_role = replica"))
        ids = [out[k] for k in ("i1", "i2", "i3", "r1", "v1")]
        await conn.execute(text("DELETE FROM asset_files WHERE asset_id = ANY(:a)"), {"a": ids})
        await conn.execute(text("DELETE FROM assets WHERE id = ANY(:a)"), {"a": ids})
        await conn.execute(text("DELETE FROM folders WHERE source_id = :s"), {"s": sid})
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))
        await conn.execute(text("DELETE FROM audit_log WHERE action = 'source.update' AND entity_id = :s"), {"s": sid})
        await conn.execute(text("DELETE FROM sources WHERE id = :s"), {"s": sid})


async def _reset(engine, world):
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE sources SET scope = 'everything', first_year = NULL WHERE id = :s"), {"s": world["sid"]})
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))


async def _revision(client, users, world) -> int:
    r = await client.get("/sources", headers=users["root"][1])
    return next(s["revision"] for s in r.json()["items"] if s["id"] == world["sid"])


async def _preview(client, users, world, **params):
    return await client.get(f"/sources/{world['sid']}/scope-preview", headers=users["root"][1], params=params)


async def test_preview_counts_and_validation(client, users, engine, world):
    await _reset(engine, world)
    r = await _preview(client, users, world, scope="year_folders", first_year=1997)
    assert r.status_code == 200, r.text
    j = r.json()
    # hidden: i2 and r1 (images), v1 (video); shown stays: i1, i3 (2002-2003 starts in 2002)
    assert (j["hide_images"], j["hide_videos"], j["show_images"], j["show_videos"]) == (2, 1, 0, 0)
    assert (j["source_id"], j["scope"], j["first_year"], j["revision"]) == (world["sid"], "year_folders", 1997, await _revision(client, users, world))
    r = await _preview(client, users, world, scope="year_folders", first_year=2003)
    assert (r.json()["hide_images"], r.json()["hide_videos"]) == (3, 1)  # i3 goes too
    r = await _preview(client, users, world, scope="everything")
    assert (r.status_code, r.json()["hide_images"], r.json()["show_images"]) == (200, 0, 0)  # as now
    assert (await _preview(client, users, world, scope="year_folders")).status_code == 422
    assert (await _preview(client, users, world, scope="everything", first_year=1997)).status_code == 422
    assert (await _preview(client, users, world, scope="other")).status_code == 422
    assert (await client.get("/sources/9999/scope-preview", headers=users["root"][1],
                             params={"scope": "everything"})).status_code == 404
    r = await client.get(f"/sources/{world['sid']}/scope-preview", headers=users["ann"][1], params={"scope": "everything"})
    assert r.status_code == 403


async def test_a_narrower_scope_hides_at_once_queues_nothing_and_is_recorded(client, users, engine, world):
    await _reset(engine, world)
    rev = await _revision(client, users, world)
    r = await client.patch(f"/sources/{world['sid']}", headers=users["root"][1],
                           json={"revision": rev, "scope": "year_folders", "first_year": 1997})
    assert r.status_code == 200, r.text
    assert r.json()["job_id"] is None
    async with engine.begin() as conn:
        d = (await conn.execute(text("SELECT detail FROM audit_log WHERE action = 'source.update' AND entity_id = :s"
                                     " ORDER BY id DESC LIMIT 1"), {"s": world["sid"]})).scalar_one()
        jobs = (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'scan_library'"))).scalar_one()
        events = (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'scan_library' AND status = 'queued'"))).scalar_one()
    assert (d["hide_images"], d["hide_videos"], d["show_images"], d["show_videos"]) == (2, 1, 0, 0)
    assert jobs == events == 0
    # the hidden folders and the photos are gone for clients; the root and the year folders stay
    h = users["ann"][1]
    assert (await client.get("/folders", headers=h, params={"parent_id": world["Family"]})).status_code == 404
    assert (await client.get("/folders", headers=h, params={"parent_id": world["2015"]})).status_code == 200
    assert (await client.get("/folders", headers=h, params={"parent_id": world["root"]})).status_code == 200
    names = [f["name"] for f in (await client.get("/folders", headers=h, params={"parent_id": world["root"]})).json()["items"]]
    assert sorted(names) == ["2002-2003", "2015"]
    r = await client.get(f"/assets/{world['i2']}", headers=h)
    assert r.status_code == 404
    assert (await client.get(f"/assets/{world['i1']}", headers=h)).status_code == 200
    # the preview now says what widening gives back
    r = await _preview(client, users, world, scope="everything")
    assert (r.json()["show_images"], r.json()["show_videos"], r.json()["hide_images"]) == (2, 1, 0)


async def test_a_wider_scope_shows_again_and_queues_a_scan(client, users, engine, world):
    await _reset(engine, world)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE sources SET scope = 'year_folders', first_year = 1997 WHERE id = :s"), {"s": world["sid"]})
    rev = await _revision(client, users, world)
    r = await client.patch(f"/sources/{world['sid']}", headers=users["root"][1], json={"revision": rev, "scope": "everything"})
    assert r.status_code == 200, r.text
    assert r.json()["job_id"] is not None and r.json()["first_year"] is None
    h = users["ann"][1]
    assert (await client.get(f"/assets/{world['i2']}", headers=h)).status_code == 200
    assert (await client.get("/folders", headers=h, params={"parent_id": world["Family"]})).status_code == 200
    # a second change while that scan is queued is refused, for a scope as for a path
    r = await client.patch(f"/sources/{world['sid']}", headers=users["root"][1],
                           json={"revision": r.json()["revision"], "scope": "year_folders", "first_year": 1997})
    assert (r.status_code, r.json()["code"]) == (409, "already_running")


async def test_an_earlier_first_year_is_wider_and_a_later_one_is_not(client, users, engine, world):
    await _reset(engine, world)
    h = users["root"][1]
    await client.patch(f"/sources/{world['sid']}", headers=h, json={"revision": await _revision(client, users, world), "scope": "year_folders",
                                                      "first_year": 2000})
    r = await client.patch(f"/sources/{world['sid']}", headers=h, json={"revision": await _revision(client, users, world), "first_year": 2010})
    assert (r.status_code, r.json()["job_id"]) == (200, None)
    r = await client.patch(f"/sources/{world['sid']}", headers=h, json={"revision": await _revision(client, users, world), "first_year": 1999})
    assert r.status_code == 200 and r.json()["job_id"] is not None
    await _reset(engine, world)


async def test_a_stale_revision_is_refused(client, users, engine, world):
    await _reset(engine, world)
    rev = await _revision(client, users, world)
    r = await client.patch(f"/sources/{world['sid']}", headers=users["root"][1],
                           json={"revision": rev + 5, "scope": "year_folders", "first_year": 1997})
    assert (r.status_code, r.json()["code"]) == (409, "revision_conflict")


async def test_a_pending_file_operation_blocks_a_scope_change(client, users, engine, world):
    await _reset(engine, world)
    async with engine.begin() as conn:
        op = (await conn.execute(text(
            "INSERT INTO fs_operations (source_id, operation, dest_path, requested_by) VALUES"
            " (:s, 'create_folder', 'Pending', :u) RETURNING id"), {"u": users["root"][0], "s": world["sid"]})).scalar_one()
    try:
        r = await client.patch(f"/sources/{world['sid']}", headers=users["root"][1],
                               json={"revision": await _revision(client, users, world), "scope": "year_folders", "first_year": 1997})
        assert (r.status_code, r.json()["code"]) == (409, "conflict")
        assert (await _preview(client, users, world, scope="year_folders", first_year=1997)).status_code == 200  # a preview is not a change
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE fs_operations SET status = 'done', finished_at = now() WHERE id = :i"), {"i": op})
