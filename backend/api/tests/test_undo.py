"""Undo: `undoChange` for tags, set items, bulk places, deleted sets and saved views; and the file
batches (`createFolder`, `listFileBatches`, `undoFileBatch`). Synthetic data only."""

import asyncio
import json
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.api import tags as tags_module
from backend.api.tests.test_assets import asset, folder
from backend.core.runner import clean_history


def H(users, name):
    return users[name][1]


@pytest.fixture(scope="module")
async def ul(engine, users):
    ids = {}
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        ids["folder"] = await folder(conn, root, "UndoTest")
        for n, name in enumerate("pqrs"):
            ids[name], _ = await asset(conn, ids["folder"], f"{name}.jpg", datetime(2012, 6, 1 + n, 12, 0))
        # r has a GPS position
        await conn.execute(
            text("INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (:a, 'exif_gps', 10, 20, 'auto')"),
            {"a": ids["r"]},
        )
        await conn.execute(text("INSERT INTO tags (name) VALUES ('undo-1'), ('undo-2')"))
        ids["t1"] = (await conn.execute(text("SELECT id FROM tags WHERE name = 'undo-1'"))).scalar_one()
        ids["t2"] = (await conn.execute(text("SELECT id FROM tags WHERE name = 'undo-2'"))).scalar_one()
        ids["place"] = (await conn.execute(text(
            "INSERT INTO places (kind, name, lat, lon, created_by) VALUES ('custom', 'Undo Town', 40, 41, :u) RETURNING id"),
            {"u": users["ann"][0]})).scalar_one()
    yield ids
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM sets"))
        await conn.execute(text("DELETE FROM saved_views"))
        await conn.execute(text("DELETE FROM tags"))
        await conn.execute(text("DELETE FROM changes"))
        await conn.execute(text("DELETE FROM jobs"))
        await conn.execute(text("DELETE FROM fs_batches"))
        await conn.execute(text("DELETE FROM asset_files WHERE folder_id = :f"), {"f": ids["folder"]})
        await conn.execute(text("DELETE FROM assets WHERE id = ANY(CAST(:i AS bigint[]))"),
                           {"i": [ids[n] for n in "pqrs"]})
        await conn.execute(text("DELETE FROM places WHERE id = :p"), {"p": ids["place"]})
        await conn.execute(text("DELETE FROM folders WHERE id = :f"), {"f": ids["folder"]})


async def row(engine, sql, **p):
    async with engine.connect() as conn:
        return (await conn.execute(text(sql), p)).mappings().first()


async def tag_row(engine, asset_id, tag_id):
    return await row(engine, "SELECT source, status, decided_by, decided_at FROM asset_tags"
                             " WHERE asset_id = :a AND tag_id = :t", a=asset_id, t=tag_id)


async def bulk(client, users, who, **body):
    r = await client.post("/assets/bulk-tags", headers=H(users, who), json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def undo(client, users, who, change_id):
    return await client.post(f"/changes/{change_id}/undo", headers=H(users, who))


# ---------------------------------------------------------------- Tags


async def test_undo_restores_a_persons_decision_as_theirs(client, users, engine, ul):
    a, t = ul["p"], ul["t1"]
    bob, ann = users["bob"][0], users["ann"][0]
    async with engine.begin() as conn:
        await conn.execute(text(
            "INSERT INTO asset_tags (asset_id, tag_id, source, status, decided_by, decided_at)"
            " VALUES (:a, :t, 'human', 'confirmed', :u, '2020-01-02 03:04:05+00')"), {"a": a, "t": t, "u": bob})
    before = await tag_row(engine, a, t)
    res = await bulk(client, users, "ann", selection={"asset_ids": [a]}, remove_tag_ids=[t])
    assert (res["changed"], res["change_id"] is not None) == (1, True)
    assert (await tag_row(engine, a, t))["status"] == "rejected"
    assert (await tag_row(engine, a, t))["decided_by"] == ann
    r = await undo(client, users, "ann", res["change_id"])
    assert r.status_code == 200 and r.json() == {"matched": 1, "changed": 1, "skipped": 0, "change_id": None}
    assert dict(await tag_row(engine, a, t)) == dict(before)  # the same person and the same time
    assert (await tag_row(engine, a, t))["decided_by"] == bob


async def test_undo_brings_back_a_rule_suggestion_as_a_suggestion(client, users, engine, ul):
    a, t = ul["q"], ul["t1"]
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (:a, :t, 'rule', 'auto')"),
                           {"a": a, "t": t})
    res = await bulk(client, users, "ann", selection={"asset_ids": [a]}, remove_tag_ids=[t])
    assert (await tag_row(engine, a, t))["status"] == "rejected"
    await undo(client, users, "ann", res["change_id"])
    got = await tag_row(engine, a, t)
    assert (got["source"], got["status"], got["decided_by"], got["decided_at"]) == ("rule", "auto", None, None)


async def test_undo_deletes_a_tag_that_did_not_exist_and_leaves_no_rejection(client, users, engine, ul):
    a, t = ul["s"], ul["t2"]
    res = await bulk(client, users, "bob", selection={"asset_ids": [a]}, add_tag_ids=[t])
    assert (await tag_row(engine, a, t))["status"] == "confirmed"
    assert (await undo(client, users, "bob", res["change_id"])).json()["changed"] == 1
    assert await tag_row(engine, a, t) is None
    # removing a tag the photo never had stores a rejection; undo takes that away again
    res = await bulk(client, users, "bob", selection={"asset_ids": [a]}, remove_tag_ids=[t])
    assert (await tag_row(engine, a, t))["status"] == "rejected"
    await undo(client, users, "bob", res["change_id"])
    assert await tag_row(engine, a, t) is None


async def test_undo_keeps_rows_changed_since_and_counts_them(client, users, engine, ul):
    a, b, t = ul["p"], ul["q"], ul["t2"]
    res = await bulk(client, users, "ann", selection={"asset_ids": [a, b]}, add_tag_ids=[t])
    assert res["changed"] == 2
    await bulk(client, users, "bob", selection={"asset_ids": [b]}, remove_tag_ids=[t])  # bob changes one
    r = await undo(client, users, "ann", res["change_id"])
    assert r.json() == {"matched": 2, "changed": 1, "skipped": 1, "change_id": None}
    assert await tag_row(engine, a, t) is None
    assert (await tag_row(engine, b, t))["status"] == "rejected"  # bob's decision stands
    await bulk(client, users, "bob", selection={"asset_ids": [b]}, add_tag_ids=[t])  # redo-like: a new change
    await bulk(client, users, "bob", selection={"asset_ids": [b]}, remove_tag_ids=[t])


async def test_undo_is_once_and_for_the_owner_or_the_admin(client, users, engine, ul):
    a, t = ul["r"], ul["t1"]
    res = await bulk(client, users, "ann", selection={"asset_ids": [a]}, add_tag_ids=[t])
    cid = res["change_id"]
    assert (await undo(client, users, "bob", cid)).status_code == 403
    assert (await client.post(f"/changes/{cid}/undo")).status_code == 401
    assert (await undo(client, users, "ann", 987654321)).status_code == 404
    assert (await tag_row(engine, a, t)) is not None  # nothing happened yet
    first = await undo(client, users, "root", cid)  # the admin may
    assert first.status_code == 200 and first.json()["changed"] == 1
    again = await undo(client, users, "ann", cid)
    assert again.status_code == 200 and again.json() == {"matched": 0, "changed": 0, "skipped": 0, "change_id": None}
    # the repeated call also does not hand out a 403 to others: ownership is checked first
    assert (await undo(client, users, "bob", cid)).status_code == 403
    done = await row(engine, "SELECT undone_by FROM changes WHERE id = :i", i=cid)
    assert done["undone_by"] == users["root"][0]


async def test_dry_run_and_no_op_return_no_change_id_and_leave_no_journal(client, users, engine, ul):
    a = ul["p"]
    async with engine.begin() as conn:  # a tag nobody has used, so the order of the tests does not matter
        t = (await conn.execute(text("INSERT INTO tags (name) VALUES ('undo-noop') RETURNING id"))).scalar_one()
    async with engine.connect() as conn:
        n_before = (await conn.execute(text("SELECT count(*) FROM changes"))).scalar_one()
        audits_before = (await conn.execute(text("SELECT count(*) FROM audit_log"))).scalar_one()
    dry = await bulk(client, users, "ann", selection={"asset_ids": [a]}, add_tag_ids=[ul["t2"]], dry_run=True)
    assert dry["change_id"] is None and dry["changed"] == 1
    await bulk(client, users, "ann", selection={"asset_ids": [a]}, add_tag_ids=[t])  # a real one, below
    again = await bulk(client, users, "ann", selection={"asset_ids": [a]}, add_tag_ids=[t])
    assert (again["changed"], again["change_id"]) == (0, None)
    async with engine.connect() as conn:
        n_after = (await conn.execute(text("SELECT count(*) FROM changes"))).scalar_one()
        audits_after = (await conn.execute(text("SELECT count(*) FROM audit_log"))).scalar_one()
    assert n_after == n_before + 1 and audits_after == audits_before + 1  # only the one real change
    assert (await tag_row(engine, a, ul["t2"])) is None


async def test_bulk_tags_pair_limit(client, users, ul, monkeypatch):
    monkeypatch.setattr(tags_module, "MAX_PAIRS", 3)
    r = await client.post("/assets/bulk-tags", headers=H(users, "ann"), json={
        "selection": {"asset_ids": [ul["p"], ul["q"]]}, "add_tag_ids": [ul["t1"]], "remove_tag_ids": [ul["t2"]]})
    assert (r.status_code, r.json()["code"]) == (422, "selection_too_large")  # 2 photos x 2 tags = 4 > 3
    r = await client.post("/assets/bulk-tags", headers=H(users, "ann"), json={
        "selection": {"asset_ids": [ul["p"]]}, "add_tag_ids": [ul["t1"]], "remove_tag_ids": [ul["t2"]]})
    assert r.status_code == 200


async def test_undo_of_tags_sends_asset_events_and_queues_xmp(client, users, engine, ul, app):
    a, t = ul["s"], ul["t1"]
    res = await bulk(client, users, "ann", selection={"asset_ids": [a]}, add_tag_ids=[t])
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'write_xmp'"))
    sub = app.state.hub.subscribe(users["bob"][0], False)
    try:
        await undo(client, users, "ann", res["change_id"])
        got = []
        end = asyncio.get_running_loop().time() + 1
        while (left := end - asyncio.get_running_loop().time()) > 0:
            try:
                got.append(json.loads(await asyncio.wait_for(sub.queue.get(), left)))
            except TimeoutError:
                break
    finally:
        app.state.hub.unsubscribe(sub)
    assert [e["data"] for e in got if e["type"] == "asset.changed"] == [{"asset_ids": [a], "aspects": ["tags"]}]
    async with engine.connect() as conn:
        queued = (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'write_xmp' AND asset_id = :a"), {"a": a})).scalar_one()
    assert queued == 1


# ---------------------------------------------------------------- Set items and set deletion


async def new_set(client, users, who, name):
    r = await client.post("/sets", headers=H(users, who), json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def set_order(client, users, who, set_id):
    r = await client.post("/assets/query", headers=H(users, who), json={"filter": {"set_id": set_id}, "sort": "set_order"})
    assert r.status_code == 200, r.text
    return [i["id"] for i in r.json()["items"]]


async def test_set_items_undo_add_remove_and_move(client, users, ul):
    p, q, r_, s_ = ul["p"], ul["q"], ul["r"], ul["s"]
    s = await new_set(client, users, "ann", "undo-items")
    base = f"/sets/{s['id']}/items"

    async def change(who, **body):
        r = await client.post(base, headers=H(users, who), json=body)
        assert r.status_code == 200, r.text
        return r.json()

    added = await change("bob", action="add", selection={"asset_ids": [p, q, r_]})
    assert added["change_id"] is not None
    assert await set_order(client, users, "ann", s["id"]) == [p, q, r_]
    moved = await change("bob", action="move", selection={"asset_ids": [r_]}, before_asset_id=p)
    assert await set_order(client, users, "ann", s["id"]) == [r_, p, q]
    await undo(client, users, "bob", moved["change_id"])
    assert await set_order(client, users, "ann", s["id"]) == [p, q, r_]  # back in the old places
    removed = await change("ann", action="remove", selection={"asset_ids": [p, r_]})
    assert await set_order(client, users, "ann", s["id"]) == [q]
    res = await undo(client, users, "ann", removed["change_id"])
    assert res.json()["changed"] == 2
    assert await set_order(client, users, "ann", s["id"]) == [p, q, r_]
    assert (await change("bob", action="add", selection={"asset_ids": [s_]}))["change_id"] is not None
    undone = await undo(client, users, "bob", added["change_id"])
    # every row is as the add left it (moves and removals were undone), so all three go
    assert undone.json() == {"matched": 3, "changed": 3, "skipped": 0, "change_id": None}
    assert await set_order(client, users, "ann", s["id"]) == [s_]


async def test_set_items_no_change_gives_no_change_id(client, users, ul):
    s = await new_set(client, users, "ann", "undo-noop")
    base = f"/sets/{s['id']}/items"
    first = await client.post(base, headers=H(users, "ann"), json={"action": "add", "selection": {"asset_ids": [ul["p"]]}})
    again = await client.post(base, headers=H(users, "ann"), json={"action": "add", "selection": {"asset_ids": [ul["p"]]}})
    assert first.json()["change_id"] is not None and again.json()["change_id"] is None
    gone = await client.post(base, headers=H(users, "ann"), json={"action": "remove", "selection": {"asset_ids": [ul["q"]]}})
    assert gone.json()["change_id"] is None


async def test_deleting_a_set_hides_it_everywhere_and_undo_restores_it_with_its_photos(client, users, engine, ul):
    p, q = ul["p"], ul["q"]
    s = await new_set(client, users, "ann", "undo-del")
    await client.post(f"/sets/{s['id']}/items", headers=H(users, "ann"),
                      json={"action": "add", "selection": {"asset_ids": [q, p]}})
    order_before = await set_order(client, users, "ann", s["id"])
    cur = (await client.get(f"/sets/{s['id']}", headers=H(users, "ann"))).json()
    r = await client.delete(f"/sets/{s['id']}", headers=H(users, "ann"), params={"revision": cur["revision"]})
    assert r.status_code == 200 and set(r.json()) == {"change_id"}
    cid = r.json()["change_id"]
    # gone for everybody, every way
    assert (await client.get(f"/sets/{s['id']}", headers=H(users, "ann"))).status_code == 404
    assert s["id"] not in [x["id"] for x in (await client.get("/sets", headers=H(users, "ann"))).json()["items"]]
    q_ = await client.post("/assets/query", headers=H(users, "ann"), json={"filter": {"set_id": s["id"]}})
    assert q_.status_code == 404
    assert (await client.get(f"/assets/{p}", headers=H(users, "ann"))).json()["set_ids"].count(s["id"]) == 0
    assert (await client.patch(f"/sets/{s['id']}", headers=H(users, "ann"), json={"revision": 1, "name": "x"})).status_code == 404
    assert (await client.post(f"/sets/{s['id']}/items", headers=H(users, "ann"),
                              json={"action": "add", "selection": {"asset_ids": [p]}})).status_code == 404
    assert (await client.delete(f"/sets/{s['id']}", headers=H(users, "ann"), params={"revision": 1})).status_code == 404
    # the row is still there for undo
    assert (await row(engine, "SELECT deleted_by FROM sets WHERE id = :i", i=s["id"]))["deleted_by"] == users["ann"][0]
    # any member may undo the deletion of any set
    res = await undo(client, users, "bob", cid)
    assert res.json() == {"matched": 1, "changed": 1, "skipped": 0, "change_id": None}
    back = (await client.get(f"/sets/{s['id']}", headers=H(users, "ann"))).json()
    assert (back["id"], back["name"], back["asset_count"]) == (s["id"], "undo-del", 2)  # same id, same photos
    assert await set_order(client, users, "ann", s["id"]) == order_before
    assert (await client.get(f"/sets/{s['id']}", headers=H(users, "root"))).status_code == 200
    assert (await undo(client, users, "ann", cid)).json()["changed"] == 0


async def test_any_member_may_delete_and_undo_any_set(client, users, ul):
    s = await new_set(client, users, "ann", "undo-perm")
    r = await client.delete(f"/sets/{s['id']}", headers=H(users, "bob"), params={"revision": 1})
    assert r.status_code == 200
    # not "cy": test_accounts changes that password and so ends its sessions
    resp = await undo(client, users, "ann", r.json()["change_id"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["changed"] == 1
    assert (await client.get(f"/sets/{s['id']}", headers=H(users, "ann"))).status_code == 200
    # changing the items of somebody else's shared set, and undoing it
    p = ul["p"]
    a = await client.post(f"/sets/{s['id']}/items", headers=H(users, "bob"),
                          json={"action": "add", "selection": {"asset_ids": [p]}})
    assert a.status_code == 200 and a.json()["changed"] == 1
    assert (await undo(client, users, "ann", a.json()["change_id"])).json()["changed"] == 1
    assert (await client.get(f"/sets/{s['id']}", headers=H(users, "ann"))).json()["asset_count"] == 0


async def test_set_events_for_delete_and_restore(client, users, ul, app):
    s = await new_set(client, users, "ann", "undo-evt")
    subs = {n: app.state.hub.subscribe(users[n][0], n == "root") for n in ("ann", "bob", "root")}

    async def drain():
        out = {}
        for n, sub in subs.items():
            got = []
            end = asyncio.get_running_loop().time() + 0.6
            while (left := end - asyncio.get_running_loop().time()) > 0:
                try:
                    got.append(json.loads(await asyncio.wait_for(sub.queue.get(), left)))
                except TimeoutError:
                    break
            out[n] = [e["data"]["change"] for e in got if e["type"] == "set.changed"]
        return out

    try:
        await drain()
        d = await client.delete(f"/sets/{s['id']}", headers=H(users, "ann"), params={"revision": 1})
        assert (await drain()) == {"ann": ["deleted"], "bob": ["deleted"], "root": ["deleted"]}
        await undo(client, users, "ann", d.json()["change_id"])
        assert (await drain()) == {"ann": ["restored"], "bob": ["restored"], "root": ["restored"]}
    finally:
        for sub in subs.values():
            app.state.hub.unsubscribe(sub)


async def test_saved_view_delete_and_undo(client, users, ul):
    r = await client.post("/saved-views", headers=H(users, "ann"), json={"name": "undo-view", "filter": {"favourite": True}})
    v = r.json()
    d = await client.delete(f"/saved-views/{v['id']}", headers=H(users, "ann"), params={"revision": v["revision"]})
    assert d.status_code == 200 and set(d.json()) == {"change_id"}
    assert v["id"] not in [x["id"] for x in (await client.get("/saved-views", headers=H(users, "ann"))).json()["items"]]
    assert (await client.patch(f"/saved-views/{v['id']}", headers=H(users, "ann"), json={"revision": 1, "name": "z"})).status_code == 404
    assert (await undo(client, users, "bob", d.json()["change_id"])).status_code == 403
    assert (await undo(client, users, "ann", d.json()["change_id"])).json()["changed"] == 1
    back = [x for x in (await client.get("/saved-views", headers=H(users, "ann"))).json()["items"] if x["id"] == v["id"]]
    assert len(back) == 1 and back[0]["filter"] == {"favourite": True} and back[0]["name"] == "undo-view"
    v2 = await client.post("/saved-views", headers=H(users, "bob"), json={"name": "bobs", "filter": {"favourite": True}})
    assert (await client.delete(f"/saved-views/{v2.json()['id']}", headers=H(users, "ann"),
                                params={"revision": 1})).status_code == 404  # private: does not exist for ann
    bad = await client.post("/saved-views", headers=H(users, "root"), json={"name": "all", "filter": {"versions": "all"}})
    assert bad.status_code == 422
    bad = await client.patch(f"/saved-views/{v['id']}", headers=H(users, "ann"), json={"revision": 3, "filter": {"versions": "all"}})
    assert bad.status_code == 422


# ---------------------------------------------------------------- Bulk place


async def loc_rows(engine, asset_id):
    async with engine.connect() as conn:
        return (await conn.execute(text(
            "SELECT source, status, place_id, batch_id FROM asset_locations WHERE asset_id = :a ORDER BY id"),
            {"a": asset_id})).all()


async def effective(engine, asset_id):
    return await row(engine, "SELECT lat, lon, place_id, location_source FROM assets WHERE id = :a", a=asset_id)


async def test_bulk_location_skips_gps_and_confirmed_by_default_and_undoes(client, users, engine, ul):
    p, q, r_ = ul["p"], ul["q"], ul["r"]
    where = {"type": "place", "place_id": ul["place"]}
    body = {"selection": {"asset_ids": [p, q, r_]}, "location": where}
    dry = await client.post("/assets/bulk-location", headers=H(users, "ann"), json={**body, "dry_run": True})
    assert dry.json() == {"matched": 3, "changed": 2, "skipped": 1, "change_id": None}  # r has GPS
    assert await loc_rows(engine, p) == []
    res = (await client.post("/assets/bulk-location", headers=H(users, "ann"), json=body)).json()
    assert (res["matched"], res["changed"], res["skipped"]) == (3, 2, 1) and res["change_id"]
    assert (await effective(engine, p))["place_id"] == ul["place"]
    assert (await effective(engine, r_))["location_source"] == "exif_gps"
    assert [(x.source, x.status, x.batch_id) for x in await loc_rows(engine, p)] == [("human", "confirmed", res["change_id"])]
    # already confirmed by a person: skipped until replace_confirmed
    again = (await client.post("/assets/bulk-location", headers=H(users, "bob"), json=body)).json()
    assert (again["changed"], again["change_id"]) == (0, None)
    point = {"type": "point", "lat": 40.1, "lon": 41.1}
    moved = (await client.post("/assets/bulk-location", headers=H(users, "bob"),
                               json={"selection": {"asset_ids": [p]}, "location": point, "replace_confirmed": True})).json()
    assert moved["changed"] == 1
    eff = await effective(engine, p)
    assert (eff["lat"], eff["lon"], eff["place_id"]) == (40.1, 41.1, ul["place"])  # nearest custom place
    # undo the second change: the first one takes effect again
    await undo(client, users, "bob", moved["change_id"])
    eff = await effective(engine, p)
    assert (eff["lat"], eff["lon"]) == (40.0, 41.0)
    # undo the first: no human entry is left, the photo has no place
    out = (await undo(client, users, "ann", res["change_id"])).json()
    assert out["changed"] == 2 and (await effective(engine, p))["lat"] is None
    assert (await effective(engine, q))["place_id"] is None


async def test_bulk_location_replacing_gps_rejects_it_and_undo_uses_it_again(client, users, engine, ul):
    r_ = ul["r"]
    where = {"type": "point", "lat": 50, "lon": 51}
    res = (await client.post("/assets/bulk-location", headers=H(users, "ann"), json={
        "selection": {"asset_ids": [r_]}, "location": where, "replace_gps": True})).json()
    assert res["changed"] == 1
    assert (await effective(engine, r_))["lat"] == 50
    assert sorted((x.source, x.status) for x in await loc_rows(engine, r_)) == [("exif_gps", "rejected"), ("human", "confirmed")]
    assert all(x.batch_id == res["change_id"] for x in await loc_rows(engine, r_))
    out = (await undo(client, users, "ann", res["change_id"])).json()
    assert out == {"matched": 2, "changed": 2, "skipped": 0, "change_id": None}
    assert (await effective(engine, r_))["lat"] == 10  # the GPS position counts again
    # "unknown": the GPS position is wrong and nothing replaces it
    unknown = (await client.post("/assets/bulk-location", headers=H(users, "ann"), json={
        "selection": {"asset_ids": [r_, ul["s"]]}, "location": {"type": "unknown"}})).json()
    assert (unknown["changed"], unknown["skipped"]) == (1, 1)
    assert (await effective(engine, r_))["lat"] is None
    await undo(client, users, "ann", unknown["change_id"])
    assert (await effective(engine, r_))["lat"] == 10


async def test_bulk_location_errors_and_events(client, users, ul):
    h = H(users, "ann")
    s = {"asset_ids": [ul["s"]]}
    for bad, code in (
        ({"selection": s, "location": {"type": "place", "place_id": 99999999}}, 404),
        ({"selection": s, "location": {"type": "point", "lat": 91, "lon": 0}}, 422),
        ({"selection": s, "location": {"type": "point", "lat": 0, "lon": 0}}, 422),
        ({"selection": s, "location": {"type": "nowhere"}}, 422),
        ({"selection": s}, 422),
        ({"selection": {"filter": {}}, "location": {"type": "unknown"}}, 422),
    ):
        r = await client.post("/assets/bulk-location", headers=h, json=bad)
        assert r.status_code == code, (bad, r.text)
    assert (await client.post("/assets/bulk-location", json={})).status_code == 401


# ---------------------------------------------------------------- Clean-up


async def test_history_cleanup(engine, users, ul, client):
    async with engine.begin() as conn:
        old_set = (await conn.execute(text(
            "INSERT INTO sets (owner_id, name, deleted_at, deleted_by) VALUES (:u, 'old-del', now() - interval '31 days', :u) RETURNING id"),
            {"u": users["ann"][0]})).scalar_one()
        new_set = (await conn.execute(text(
            "INSERT INTO sets (owner_id, name, deleted_at, deleted_by) VALUES (:u, 'new-del', now() - interval '29 days', :u) RETURNING id"),
            {"u": users["ann"][0]})).scalar_one()
        old_view = (await conn.execute(text(
            "INSERT INTO saved_views (owner_id, name, filter, deleted_at, deleted_by)"
            " VALUES (:u, 'old-view', '{}', now() - interval '40 days', :u) RETURNING id"), {"u": users["ann"][0]})).scalar_one()
        aid = (await conn.execute(text("INSERT INTO audit_log (user_id, action, entity_type) VALUES (:u, 'x', 'asset') RETURNING id"),
                                  {"u": users["ann"][0]})).scalar_one()
        await conn.execute(text("SELECT start_change(:a, 'asset_tags')"), {"a": aid})
        # the undo trigger refuses every UPDATE of a change except marking it undone
        await conn.execute(text("ALTER TABLE changes DISABLE TRIGGER changes_undo"))
        await conn.execute(text("UPDATE changes SET created_at = now() - interval '31 days' WHERE id = :a"), {"a": aid})
        await conn.execute(text("ALTER TABLE changes ENABLE TRIGGER changes_undo"))
        fresh = (await conn.execute(text("INSERT INTO audit_log (user_id, action, entity_type) VALUES (:u, 'x', 'asset') RETURNING id"),
                                    {"u": users["ann"][0]})).scalar_one()
        await conn.execute(text("SELECT start_change(:a, 'asset_tags')"), {"a": fresh})
        # batches: an old finished one goes, an old one with a pending operation stays, and so does a new one
        b_old = (await conn.execute(text("INSERT INTO fs_batches (action, requested_by, created_at) VALUES ('create_folder', :u, now() - interval '91 days') RETURNING id"),
                                    {"u": users["ann"][0]})).scalar_one()
        b_busy = (await conn.execute(text("INSERT INTO fs_batches (action, requested_by, created_at) VALUES ('create_folder', :u, now() - interval '91 days') RETURNING id"),
                                     {"u": users["ann"][0]})).scalar_one()
        await conn.execute(text("INSERT INTO fs_operations (operation, dest_path, requested_by, batch_id) VALUES ('create_folder', 'CleanupBusy', :u, :b)"),
                           {"u": users["ann"][0], "b": b_busy})
        b_new = (await conn.execute(text("INSERT INTO fs_batches (action, requested_by) VALUES ('create_folder', :u) RETURNING id"),
                                    {"u": users["ann"][0]})).scalar_one()
    await clean_history(engine)
    async with engine.connect() as conn:
        sets = set((await conn.execute(text("SELECT id FROM sets WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": [old_set, new_set]})).scalars())
        views = set((await conn.execute(text("SELECT id FROM saved_views WHERE id = :i"), {"i": old_view})).scalars())
        changes = set((await conn.execute(text("SELECT id FROM changes WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": [aid, fresh]})).scalars())
        batches = set((await conn.execute(text("SELECT id FROM fs_batches WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": [b_old, b_busy, b_new]})).scalars())
    assert (sets, views, changes) == ({new_set}, set(), {fresh})
    assert batches == {b_busy, b_new}
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM fs_batches"))
        await conn.execute(text("DELETE FROM sets WHERE id = :i"), {"i": new_set})


# ---------------------------------------------------------------- File batches and new folders


@pytest.fixture
def writable(client, settings):
    settings.library_root.mkdir(parents=True, exist_ok=True)
    app = client._transport.app
    app.state.settings = settings.model_copy(update={"library_writable": True})
    yield
    app.state.settings = settings


async def make_batch(engine, users, moves=2, undone=0):
    """A finished move batch of `moves` done operations; the first `undone` have a done reversal."""
    async with engine.begin() as conn:
        b = (await conn.execute(text("INSERT INTO fs_batches (action, requested_by) VALUES ('move', :u) RETURNING id"),
                                {"u": users["root"][0]})).scalar_one()
        ops = []
        for n in range(moves):
            ops.append((await conn.execute(text(
                "INSERT INTO fs_operations (operation, status, source_path, dest_path, content_hash, requested_by, batch_id, finished_at)"
                " VALUES ('move_file', 'done', :s, :d, :h, :u, :b, now()) RETURNING id"),
                {"s": f"BatchTest/src{n}.jpg", "d": f"BatchTest/dst{n}.jpg", "h": bytes([n + 1]) * 32,
                 "u": users["root"][0], "b": b})).scalar_one())
        if undone:
            u = (await conn.execute(text("INSERT INTO fs_batches (action, undoes_id, requested_by) VALUES ('undo', :t, :u) RETURNING id"),
                                    {"t": b, "u": users["root"][0]})).scalar_one()
            for n in range(undone):
                await conn.execute(text(
                    "INSERT INTO fs_operations (operation, status, source_path, dest_path, content_hash, requested_by, batch_id, undoes_id, finished_at)"
                    " VALUES ('move_file', 'done', :s, :d, :h, :u, :b, :o, now())"),
                    {"s": f"BatchTest/dst{n}.jpg", "d": f"BatchTest/src{n}.jpg", "h": bytes([n + 1]) * 32,
                     "u": users["root"][0], "b": u, "o": ops[n]})
    return b


async def batch_info(client, users, batch_id):
    r = await client.get("/file-batches", headers=H(users, "root"), params={"limit": 500})
    assert r.status_code == 200, r.text
    return next(i for i in r.json()["items"] if i["id"] == batch_id)


async def test_list_file_batches_counts_and_undoable(client, users, engine, ul):
    fresh = await make_batch(engine, users, moves=2)
    half = await make_batch(engine, users, moves=2, undone=1)
    full = await make_batch(engine, users, moves=2, undone=2)
    got = await batch_info(client, users, fresh)
    assert got["counts"] == {"files": 2, "folders": 0, "pending": 0, "done": 2, "failed": 0, "undone": 0}
    assert (got["action"], got["undoes_id"], got["undoable"]) == ("move", None, True)
    assert (await batch_info(client, users, half))["counts"]["undone"] == 1
    assert (await batch_info(client, users, half))["undoable"] is True  # one is left
    assert (await batch_info(client, users, full))["undoable"] is False
    # the undo batch itself can be undone (redo): its operations are done and not reversed
    undo_batch = (await row(engine, "SELECT id FROM fs_batches WHERE undoes_id = :b", b=full))["id"]
    info = await batch_info(client, users, undo_batch)
    assert (info["action"], info["undoes_id"], info["undoable"]) == ("undo", full, True)
    # a live job makes it not undoable now
    async with engine.begin() as conn:
        job = (await conn.execute(text("SELECT enqueue_job('undo_file_batch', :k, NULL, CAST('{}' AS jsonb))"), {"k": f"batch:{fresh}"})).scalar_one()
        await conn.execute(text("UPDATE fs_batches SET job_id = :j WHERE id = :b"), {"j": job, "b": fresh})
    assert (await batch_info(client, users, fresh))["undoable"] is False
    r = await client.get("/file-batches", headers=H(users, "ann"))
    assert r.status_code == 403
    # paging
    page = (await client.get("/file-batches", headers=H(users, "root"), params={"limit": 1})).json()
    assert len(page["items"]) == 1 and page["next_cursor"]
    nxt = (await client.get("/file-batches", headers=H(users, "root"), params={"limit": 1, "cursor": page["next_cursor"]})).json()
    assert nxt["items"][0]["id"] < page["items"][0]["id"]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs"))
        await conn.execute(text("DELETE FROM fs_batches"))


async def test_undo_file_batch_rules(client, users, engine, ul, writable, settings):
    app = client._transport.app
    batch = await make_batch(engine, users, moves=2)
    url = f"/file-batches/{batch}/undo"
    assert (await client.post(url, headers=H(users, "ann"))).status_code == 403
    assert (await client.post(url)).status_code == 401
    assert (await client.post("/file-batches/987654321/undo", headers=H(users, "root"))).status_code == 404
    app.state.settings = settings  # read-only
    r = await client.post(url, headers=H(users, "root"))
    assert (r.status_code, r.json()["code"]) == (409, "library_read_only")
    app.state.settings = settings.model_copy(update={"library_writable": True})
    r = await client.post(url, headers=H(users, "root"))
    assert r.status_code == 202, r.text
    new_batch, job_id = r.json()["batch_id"], r.json()["job_id"]
    meta = await row(engine, "SELECT action, undoes_id, job_id, requested_by FROM fs_batches WHERE id = :b", b=new_batch)
    assert (meta["action"], meta["undoes_id"], meta["job_id"], meta["requested_by"]) == ("undo", batch, job_id, users["root"][0])
    job = await row(engine, "SELECT job_type, dedupe_key, payload, created_by, status FROM jobs WHERE id = :j", j=job_id)
    assert (job["job_type"], job["dedupe_key"], job["payload"], job["created_by"], job["status"]) == (
        "undo_file_batch", f"batch:{batch}", {"batch_id": new_batch}, users["root"][0], "queued")
    again = await client.post(url, headers=H(users, "root"))
    assert (again.status_code, again.json()["code"]) == (409, "already_running")
    # the undo batch is also running: undoing the undo is refused for the same reason
    assert (await client.post(f"/file-batches/{new_batch}/undo", headers=H(users, "root"))).status_code == 409
    # the job finishes with every operation reversed: nothing is left to undo
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE jobs SET status = 'done', finished_at = now() WHERE id = :j"), {"j": job_id})
        for o in (await conn.execute(text("SELECT id, source_path, dest_path, content_hash FROM fs_operations WHERE batch_id = :b"), {"b": batch})).all():
            await conn.execute(text(
                "INSERT INTO fs_operations (operation, status, source_path, dest_path, content_hash, requested_by, batch_id, undoes_id, finished_at)"
                " VALUES ('move_file', 'done', :s, :d, :h, :u, :b, :o, now())"),
                {"s": o.dest_path, "d": o.source_path, "h": o.content_hash, "u": users["root"][0], "b": new_batch, "o": o.id})
    r = await client.post(url, headers=H(users, "root"))
    assert (r.status_code, r.json()["code"]) == (409, "nothing_to_undo")
    # redo: undoing the undo batch is allowed again once its job is done
    r = await client.post(f"/file-batches/{new_batch}/undo", headers=H(users, "root"))
    assert r.status_code == 202, r.text
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs"))
        await conn.execute(text("DELETE FROM fs_batches"))


async def test_undo_file_batch_needs_a_reachable_library(client, users, engine, ul, settings):
    app = client._transport.app
    batch = await make_batch(engine, users, moves=1)
    app.state.settings = settings.model_copy(update={"library_writable": True})
    async with engine.begin() as conn:  # the source's folder is not there (the database holds the path)
        row = (await conn.execute(text("SELECT id, path, path_key FROM sources WHERE output_dir = ''"))).one()
        await conn.execute(text("UPDATE sources SET path = :p, path_key = :k WHERE id = :i"),
                           {"p": row.path + "-not-there", "k": row.path_key + "-not-there", "i": row.id})
    try:
        r = await client.post(f"/file-batches/{batch}/undo", headers=H(users, "root"))
        assert (r.status_code, r.json()["code"]) == (409, "library_unavailable")
    finally:
        app.state.settings = settings
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE sources SET path = :p, path_key = :k WHERE id = :i"),
                               {"p": row.path, "k": row.path_key, "i": row.id})
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM fs_batches"))


async def test_list_file_operations(client, users, engine, ul):
    batch = await make_batch(engine, users, moves=3)
    r = await client.get("/file-operations", headers=H(users, "root"), params={"batch_id": batch, "limit": 2})
    body = r.json()
    assert r.status_code == 200 and len(body["items"]) == 2 and body["next_cursor"]
    first = body["items"][0]
    assert first["batch_id"] == batch and first["status"] == "done" and first["undoes_id"] is None
    assert {"id", "operation", "status", "batch_id", "undoes_id", "file_id", "source_path", "dest_path",
            "error_code", "requested_by", "created_at", "finished_at"} <= set(first)
    rest = (await client.get("/file-operations", headers=H(users, "root"),
                             params={"batch_id": batch, "limit": 2, "cursor": body["next_cursor"]})).json()
    assert len(rest["items"]) == 1 and rest["next_cursor"] is None
    assert (await client.get("/file-operations", headers=H(users, "ann"))).status_code == 403
    assert (await client.get("/file-operations", headers=H(users, "root"), params={"status": "weird"})).status_code == 422
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM fs_batches"))


async def test_create_folder(client, users, engine, ul, writable, settings):
    app = client._transport.app
    h = H(users, "root")
    library = settings.library_root
    (library / "2030").mkdir(parents=True, exist_ok=True)
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        year = await folder(conn, root, "2030")
        orig = await folder(conn, year, "[Originals]")
    (library / "2030" / "[Originals]").mkdir(exist_ok=True)

    r = await client.post("/folders", headers=h, json={"parent_id": year, "name": "05 Trip"})
    assert r.status_code == 201, r.text
    f = r.json()
    assert (f["name"], f["parent_id"], f["relative_path"], f["folder_count"], f["asset_count"],
            f["total_file_count"], f["total_bytes"]) == ("05 Trip", year, "2030/05 Trip", 0, 0, 0, 0)
    assert (library / "2030" / "05 Trip").is_dir()
    from pathlib import Path

    import yaml
    spec = yaml.safe_load((Path(__file__).parents[3] / "docs" / "openapi.yaml").read_text(encoding="utf-8"))
    assert set(spec["components"]["schemas"]["Folder"]["required"]) <= set(f)
    in_db = await row(engine, "SELECT id, parent_id FROM folders WHERE id = :i", i=f["id"])
    assert in_db["parent_id"] == year
    # one batch with one done operation, which the batch list shows as undoable
    ops = (await client.get("/file-operations", headers=h, params={"batch_id": f["batch_id"]})).json()["items"]
    assert [(o["operation"], o["status"], o["dest_path"]) for o in ops] == [("create_folder", "done", "2030/05 Trip")]
    info = await batch_info(client, users, f["batch_id"])
    assert (info["action"], info["job_id"], info["counts"]["folders"], info["undoable"]) == ("create_folder", None, 1, True)
    # shows up in the list, empty
    kids = (await client.get("/folders", headers=h, params={"parent_id": year})).json()["items"]
    assert [k["name"] for k in kids] == ["05 Trip"]  # [Originals] is not listed

    assert (await client.post("/folders", headers=h, json={"parent_id": year, "name": "05 Trip"})).json()["code"] == "already_exists"
    r = await client.post("/folders", headers=h, json={"parent_id": year, "name": "05 TRIP"})
    assert (r.status_code, r.json()["code"]) == (409, "already_exists")  # any case
    for name in ("[Originals]", "[originals]", "[ORIGINALS]"):
        r = await client.post("/folders", headers=h, json={"parent_id": year, "name": name})
        assert r.status_code == 422, name
    for name in ("a/b", "", "x:y", ".hidden", "bad."):
        assert (await client.post("/folders", headers=h, json={"parent_id": year, "name": name})).status_code == 422, name
    assert (await client.post("/folders", headers=h, json={"parent_id": orig, "name": "x"})).status_code == 404
    assert (await client.post("/folders", headers=h, json={"parent_id": 987654321, "name": "x"})).status_code == 404
    async with engine.begin() as conn:  # the first source takes everything in tests; this is its year rule
        await conn.execute(text("UPDATE sources SET scope = 'year_folders', first_year = 1997 WHERE id = 1"))
    try:
        assert (await client.post("/folders", headers=h, json={"parent_id": root, "name": "NotAYear"})).status_code == 422
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE sources SET scope = 'everything', first_year = NULL WHERE id = 1"))
    assert (await client.post("/folders", headers=h, json={"parent_id": year, "name": "x"} | {"extra": 1})).status_code == 422
    # Hebrew names work
    r = await client.post("/folders", headers=h, json={"parent_id": year, "name": "טיול"})
    assert r.status_code == 201 and (library / "2030" / "טיול").is_dir()
    # permissions and the read-only switch
    assert (await client.post("/folders", headers=H(users, "ann"), json={"parent_id": year, "name": "z"})).status_code == 403
    app.state.settings = settings
    r = await client.post("/folders", headers=h, json={"parent_id": year, "name": "z"})
    assert (r.status_code, r.json()["code"]) == (409, "library_read_only")
    assert not (library / "2030" / "z").exists()
    # something already on disk that the library does not know yet: left alone
    app.state.settings = settings.model_copy(update={"library_writable": True})
    (library / "2030" / "Surprise").mkdir()
    r = await client.post("/folders", headers=h, json={"parent_id": year, "name": "surprise"})
    assert (r.status_code, r.json()["code"]) == (409, "already_exists")
    failed = await row(engine, "SELECT status, error_code FROM fs_operations WHERE dest_path = '2030/surprise'")
    assert (failed["status"], failed["error_code"]) == ("failed", "destination_exists")
    # a parent that is gone from the disk
    (library / "2030" / "טיול").rmdir()
    async with engine.begin() as conn:
        gone = await folder(conn, year, "Vanished")
    r = await client.post("/folders", headers=h, json={"parent_id": gone, "name": "child"})
    assert (r.status_code, r.json()["code"]) == (409, "library_unavailable")
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM fs_batches"))
        await conn.execute(text("DELETE FROM folders WHERE path_key LIKE '2030%' AND parent_id IS NOT NULL AND id NOT IN (:y)"), {"y": year})
        await conn.execute(text("DELETE FROM folders WHERE id = :y"), {"y": year})
