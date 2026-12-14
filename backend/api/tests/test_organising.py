"""Tags, sets, saved views, the body size limit and the events they send."""

import asyncio
import json
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.api import selection
from backend.api.tests.test_assets import asset, folder
from backend.core import events


@pytest.fixture(scope="module")
async def lib(engine, users):
    """Four photos of their own; everything is removed afterwards so other modules see no change."""
    ids = {}
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        ids["folder"] = await folder(conn, root, "OrgTest")
        for n, name in enumerate("pqrs"):
            ids[name], _ = await asset(conn, ids["folder"], f"{name}.jpg", datetime(2010, 3, 1 + n, 12, 0))
    yield ids
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM sets"))
        await conn.execute(text("DELETE FROM saved_views"))
        await conn.execute(text("DELETE FROM tags"))
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'write_xmp'"))
        await conn.execute(text("DELETE FROM asset_files WHERE folder_id = :f"), {"f": ids["folder"]})
        await conn.execute(text("DELETE FROM assets WHERE id = ANY(CAST(:i AS bigint[]))"),
                           {"i": [ids[n] for n in "pqrs"]})
        await conn.execute(text("DELETE FROM folders WHERE id = :f"), {"f": ids["folder"]})


def H(users, name):
    return users[name][1]


def counts(body):
    """The three counts of a BulkResult; `change_id` is checked in test_undo.py."""
    return {k: body[k] for k in ("matched", "changed", "skipped")}


async def make_tag(client, users, name, who="ann", kind=None):
    body = {"name": name, **({"kind": kind} if kind else {})}
    r = await client.post("/tags", headers=H(users, who), json=body)
    assert r.status_code in (200, 201), r.text
    return r.json()


async def ids_for(client, users, who="ann", **filter):
    r = await client.post("/assets/query", headers=H(users, who), json={"filter": filter, "limit": 500})
    assert r.status_code == 200, r.text
    return {i["id"] for i in r.json()["items"]}


# ---------------------------------------------------------------- Tags


async def test_create_tag_is_idempotent_ignoring_case(client, users, lib):
    r = await client.post("/tags", headers=H(users, "ann"), json={"name": "  Beach Day ", "kind": "event"})
    assert r.status_code == 201
    tag = r.json()
    assert tag["name"] == "Beach Day" and tag["kind"] == "event" and tag["asset_count"] == 0 and tag["revision"] == 1
    again = await client.post("/tags", headers=H(users, "bob"), json={"name": "beach DAY"})
    assert again.status_code == 200 and again.json()["id"] == tag["id"] and again.json()["kind"] == "event"
    for bad in ({"name": "   "}, {"name": "x" * 101}, {"name": "a", "kind": "nope"}, {"name": "a", "x": 1}, {}):
        assert (await client.post("/tags", headers=H(users, "ann"), json=bad)).status_code == 422, bad


async def test_list_tags_filters_and_pages(client, users, lib):
    for name in ("alpha-t", "Alpine-t", "בית-t", "gamma-t"):
        await make_tag(client, users, name, kind="object" if name.lower().startswith("al") else None)
    h = H(users, "bob")
    items = (await client.get("/tags", headers=h, params={"q": "AL", "kind": "object"})).json()["items"]
    assert [t["name"] for t in items] == ["alpha-t", "Alpine-t"]
    assert [t["name"] for t in (await client.get("/tags", headers=h, params={"q": "בי"})).json()["items"]] == ["בית-t"]
    assert (await client.get("/tags", headers=h, params={"q": "100%_"})).json()["items"] == []  # no wildcards
    seen, cursor = [], None
    for _ in range(20):
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        page = (await client.get("/tags", headers=h, params=params)).json()
        seen += [t["id"] for t in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    everything = [t["id"] for t in (await client.get("/tags", headers=h, params={"limit": 500})).json()["items"]]
    assert seen == everything and len(set(seen)) == len(seen) >= 5
    bad = await client.get("/tags", headers=h, params={"cursor": "junk"})
    assert (bad.status_code, bad.json()["code"]) == (422, "invalid_cursor")
    page = (await client.get("/tags", headers=h, params={"limit": 1})).json()
    moved = await client.get("/tags", headers=h, params={"cursor": page["next_cursor"], "kind": "scene"})
    assert moved.json()["code"] == "invalid_cursor"  # the parameters changed


async def test_update_and_delete_tag(client, users, lib):
    a = await make_tag(client, users, "upd-a")
    b = await make_tag(client, users, "upd-b")
    r = await client.patch(f"/tags/{a['id']}", headers=H(users, "bob"), json={"revision": a["revision"], "name": "UPD-A2", "kind": "scene"})
    assert r.status_code == 200 and r.json()["name"] == "UPD-A2" and r.json()["revision"] == a["revision"] + 1
    stale = await client.patch(f"/tags/{a['id']}", headers=H(users, "ann"), json={"revision": a["revision"], "name": "zzz"})
    assert (stale.status_code, stale.json()["code"], stale.json()["details"]["current_revision"]) == (409, "revision_conflict", 2)
    taken = await client.patch(f"/tags/{b['id']}", headers=H(users, "ann"), json={"revision": 1, "name": "upd-a2"})
    assert (taken.status_code, taken.json()["code"]) == (409, "already_exists")
    same = await client.patch(f"/tags/{b['id']}", headers=H(users, "ann"), json={"revision": 1, "name": "UPD-B"})
    assert same.status_code == 200  # only the case changed
    assert (await client.patch("/tags/99999", headers=H(users, "ann"), json={"revision": 1})).status_code == 404
    assert (await client.patch(f"/tags/{b['id']}", headers=H(users, "ann"), json={"name": "q"})).status_code == 422

    d = await client.delete(f"/tags/{b['id']}", headers=H(users, "ann"), params={"revision": 2})
    assert d.status_code == 403
    assert (await client.delete(f"/tags/{b['id']}", headers=H(users, "root"), params={"revision": 1})).status_code == 409
    assert (await client.delete(f"/tags/{b['id']}", headers=H(users, "root"))).status_code == 422
    assert (await client.delete(f"/tags/{b['id']}", headers=H(users, "root"), params={"revision": 2})).status_code == 204
    assert (await client.delete(f"/tags/{b['id']}", headers=H(users, "root"), params={"revision": 2})).status_code == 404


async def test_bulk_tags_confirm_reject_and_keep_decisions(client, users, lib, engine):
    L = lib
    t1, t2 = await make_tag(client, users, "bulk-1"), await make_tag(client, users, "bulk-2")
    async with engine.begin() as conn:  # a rule put t2 on p; nobody has decided yet
        await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (:a, :t, 'rule', 'auto')"),
                           {"a": L["p"], "t": t2["id"]})
    h = H(users, "ann")
    body = {"selection": {"asset_ids": [L["p"], L["q"]]}, "add_tag_ids": [t1["id"]], "remove_tag_ids": [t2["id"]]}
    dry = await client.post("/assets/bulk-tags", headers=h, json={**body, "dry_run": True})
    assert counts(dry.json()) == {"matched": 2, "changed": 2, "skipped": 0}
    assert await ids_for(client, users, tag_ids=[t1["id"]]) == set()  # nothing was written
    r = await client.post("/assets/bulk-tags", headers=h, json=body)
    assert counts(r.json()) == {"matched": 2, "changed": 2, "skipped": 0}
    assert await ids_for(client, users, tag_ids=[t1["id"]]) == {L["p"], L["q"]}
    async with engine.connect() as conn:
        rows = {(r.asset_id, r.tag_id): r for r in await conn.execute(text("SELECT * FROM asset_tags WHERE tag_id IN (:a, :b)"), {"a": t1["id"], "b": t2["id"]})}
    ann = users["ann"][0]
    assert rows[(L["p"], t1["id"])].status == "confirmed" and rows[(L["p"], t1["id"])].decided_by == ann
    assert rows[(L["p"], t1["id"])].decided_at is not None and rows[(L["p"], t1["id"])].source == "human"
    assert rows[(L["p"], t2["id"])].status == "rejected" and rows[(L["p"], t2["id"])].source == "rule"  # kept as a rejection
    assert rows[(L["q"], t2["id"])].status == "rejected" and rows[(L["q"], t2["id"])].decided_by == ann  # never had it
    assert [t["name"] for t in (await client.get(f"/assets/{L['p']}", headers=h)).json()["tags"]] == ["bulk-1"]
    again = await client.post("/assets/bulk-tags", headers=H(users, "bob"), json=body)
    assert counts(again.json()) == {"matched": 2, "changed": 0, "skipped": 2}
    # a person may change their mind: adding lifts a rejection
    back = await client.post("/assets/bulk-tags", headers=H(users, "bob"),
                             json={"selection": {"asset_ids": [L["p"]]}, "add_tag_ids": [t2["id"]]})
    assert back.json()["changed"] == 1
    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT status, decided_by FROM asset_tags WHERE asset_id = :a AND tag_id = :t"),
                                  {"a": L["p"], "t": t2["id"]})).one()
    assert (row.status, row.decided_by) == ("confirmed", users["bob"][0])
    by_name = {t["name"]: t["asset_count"] for t in (await client.get("/tags", headers=h, params={"q": "bulk-"})).json()["items"]}
    assert by_name == {"bulk-1": 2, "bulk-2": 1}


async def test_bulk_tags_by_filter_and_errors(client, users, lib, monkeypatch):
    L, h = lib, H(users, "bob")
    t = await make_tag(client, users, "bulk-filter")
    day = {"taken_from": "2010-03-01", "taken_to": "2010-03-02"}
    r = await client.post("/assets/bulk-tags", headers=h, json={"selection": {"filter": day}, "add_tag_ids": [t["id"]]})
    assert counts(r.json()) == {"matched": 2, "changed": 2, "skipped": 0}
    assert await ids_for(client, users, tag_ids=[t["id"]]) == {L["p"], L["q"]}
    monkeypatch.setattr(selection, "MAX_SELECTION", 1)
    big = await client.post("/assets/bulk-tags", headers=h, json={"selection": {"filter": day}, "add_tag_ids": [t["id"]]})
    assert (big.status_code, big.json()["code"]) == (422, "selection_too_large")
    monkeypatch.undo()
    s = {"asset_ids": [L["p"]]}
    for bad, code in (
        ({"selection": s}, 422),  # nothing to do
        ({"selection": s, "add_tag_ids": [t["id"]], "remove_tag_ids": [t["id"]]}, 422),
        ({"selection": {"filter": {}}, "add_tag_ids": [t["id"]]}, 422),  # a filter needs a condition
        ({"selection": {"filter": {"versions": "all"}}, "add_tag_ids": [t["id"]]}, 422),
        ({"selection": {"asset_ids": [L["p"]], "filter": day}, "add_tag_ids": [t["id"]]}, 422),
        ({"selection": {"asset_ids": []}, "add_tag_ids": [t["id"]]}, 422),
        ({"selection": s, "add_tag_ids": [99999]}, 404),
        ({"selection": {"asset_ids": [L["p"], 987654]}, "add_tag_ids": [t["id"]]}, 404),
        ({"selection": s, "add_tag_ids": list(range(1, 52))}, 422),
        ({"selection": {"filter": {"set_id": 99999}}, "add_tag_ids": [t["id"]]}, 404),
    ):
        r = await client.post("/assets/bulk-tags", headers=h, json=bad)
        assert r.status_code == code, (bad, r.text)


async def test_deleting_a_tag_removes_it_everywhere(client, users, lib, engine):
    t = await make_tag(client, users, "doomed")
    await client.post("/assets/bulk-tags", headers=H(users, "ann"),
                      json={"selection": {"asset_ids": [lib["p"], lib["q"]]}, "add_tag_ids": [t["id"]], "remove_tag_ids": []})
    assert (await client.delete(f"/tags/{t['id']}", headers=H(users, "root"), params={"revision": 1})).status_code == 204
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM asset_tags WHERE tag_id = :t"), {"t": t["id"]})).scalar_one() == 0


# ---------------------------------------------------------------- Filters


async def test_every_tag_and_set_filter_in_query_and_timeline(client, users, lib):
    L = lib
    t = await make_tag(client, users, "filt-1")
    u = await make_tag(client, users, "filt-2")
    h = H(users, "ann")
    await client.post("/assets/bulk-tags", headers=h, json={"selection": {"asset_ids": [L["p"], L["q"]]}, "add_tag_ids": [t["id"]]})
    await client.post("/assets/bulk-tags", headers=h, json={"selection": {"asset_ids": [L["q"], L["r"]]}, "add_tag_ids": [u["id"]]})
    await client.post("/assets/bulk-tags", headers=h, json={"selection": {"asset_ids": [L["q"]]}, "remove_tag_ids": [t["id"]]})
    s = (await client.post("/sets", headers=h, json={"name": "filt"})).json()
    await client.post(f"/sets/{s['id']}/items", headers=h, json={"action": "add", "selection": {"asset_ids": [L["q"], L["p"]]}})
    assert await ids_for(client, users, tag_ids=[t["id"]]) == {L["p"]}  # q's tag was rejected
    assert await ids_for(client, users, tag_ids=[u["id"]]) == {L["q"], L["r"]}
    assert await ids_for(client, users, tag_ids=[t["id"], u["id"]]) == set()
    assert await ids_for(client, users, set_id=s["id"]) == {L["p"], L["q"]}
    assert await ids_for(client, users, set_id=s["id"], tag_ids=[u["id"]]) == {L["q"]}
    assert (await client.post("/assets/query", headers=H(users, "bob"), json={"filter": {"set_id": s["id"]}})).status_code == 200
    tl = await client.post("/assets/timeline", headers=h, json={"group_by": "day", "filter": {"set_id": s["id"], "tag_ids": [u["id"]]}})
    assert [(b["period"], b["count"]) for b in tl.json()["buckets"]] == [("2010-03-02", 1)]
    assert (await client.post("/assets/timeline", headers=H(users, "root"), json={"group_by": "year", "filter": {"set_id": s["id"]}})).status_code == 200
    tl = await client.post("/assets/timeline", headers=h, json={"group_by": "year", "filter": {"tag_ids": [t["id"]]}})
    assert [(b["period"], b["count"]) for b in tl.json()["buckets"]] == [("2010", 1)]
    ordered = await client.post("/assets/query", headers=h, json={"filter": {"set_id": s["id"]}, "sort": "set_order"})
    assert [i["id"] for i in ordered.json()["items"]] == [L["q"], L["p"]]


# ---------------------------------------------------------------- Sets


async def new_set(client, users, who, name, **extra):
    r = await client.post("/sets", headers=H(users, who), json={"name": name, **extra})
    assert r.status_code == 201, r.text
    return r.json()


async def test_every_set_is_shared_and_any_member_manages_it(client, users, lib):
    a_set = await new_set(client, users, "ann", "Zed", description="d")
    b_set = await new_set(client, users, "ann", "Alpha")
    assert a_set["owner_id"] == users["ann"][0] and a_set["asset_count"] == 0 and a_set["description"] == "d"
    assert "visibility" not in a_set
    names = lambda r: [s["name"] for s in r.json()["items"] if s["id"] in (a_set["id"], b_set["id"])]  # noqa: E731
    for who in ("ann", "bob", "root"):
        assert names(await client.get("/sets", headers=H(users, who))) == ["Alpha", "Zed"]
        assert (await client.get(f"/sets/{b_set['id']}", headers=H(users, who))).status_code == 200
    r = await client.post(f"/sets/{a_set['id']}/items", headers=H(users, "bob"), json={"action": "add", "selection": {"asset_ids": [lib["p"]]}})
    assert r.status_code == 200 and r.json()["changed"] == 1
    r = await client.patch(f"/sets/{b_set['id']}", headers=H(users, "bob"), json={"revision": 1, "name": "x"})
    assert r.status_code == 200 and r.json()["name"] == "x" and r.json()["revision"] == 2
    r = await client.patch(f"/sets/{b_set['id']}", headers=H(users, "root"), json={"revision": 2, "name": "Renamed", "description": "by admin"})
    assert r.status_code == 200 and r.json()["name"] == "Renamed" and r.json()["revision"] == 3
    stale = await client.patch(f"/sets/{b_set['id']}", headers=H(users, "ann"), json={"revision": 1, "name": "x"})
    assert (stale.status_code, stale.json()["details"]["current_revision"]) == (409, 3)
    assert (await client.patch(f"/sets/{b_set['id']}", headers=H(users, "ann"), json={"revision": 3, "name": None})).status_code == 422
    # sets have no visibility any more
    for body in ({"revision": 3, "visibility": "shared"}, {"revision": 3, "visibility": "private"}):
        assert (await client.patch(f"/sets/{b_set['id']}", headers=H(users, "ann"), json=body)).status_code == 422
    assert (await client.delete(f"/sets/{b_set['id']}", headers=H(users, "bob"), params={"revision": 1})).status_code == 409
    assert (await client.delete(f"/sets/{b_set['id']}", headers=H(users, "bob"), params={"revision": 3})).status_code == 200
    assert (await client.get(f"/sets/{b_set['id']}", headers=H(users, "ann"))).status_code == 404
    for bad in ({"name": ""}, {"name": "x", "visibility": "shared"}, {"name": "x", "visibility": "private"},
                {"name": "x", "owner_id": 1}, {"name": "x", "description": "d" * 2001}):
        r = await client.post("/sets", headers=H(users, "ann"), json=bad)
        assert (r.status_code, r.json()["code"]) == (422, "validation_failed"), bad


async def test_set_items_add_remove_move_cover(client, users, lib):
    L = lib
    s = await new_set(client, users, "ann", "items")
    base = f"/sets/{s['id']}/items"

    async def change(who, **body):
        r = await client.post(base, headers=H(users, who), json=body)
        assert r.status_code == 200, r.text
        return r.json()

    async def order():
        r = await client.post("/assets/query", headers=H(users, "ann"), json={"filter": {"set_id": s["id"]}, "sort": "set_order"})
        return [i["id"] for i in r.json()["items"]]

    assert counts(await change("bob", action="add", selection={"asset_ids": [L["p"], L["q"], L["r"]]})) == {"matched": 3, "changed": 3, "skipped": 0}
    assert counts(await change("bob", action="add", selection={"asset_ids": [L["q"], L["s"]]})) == {"matched": 2, "changed": 1, "skipped": 1}
    assert await order() == [L["p"], L["q"], L["r"], L["s"]]
    assert (await client.get(f"/sets/{s['id']}", headers=H(users, "ann"))).json()["asset_count"] == 4
    assert counts(await change("bob", action="move", selection={"asset_ids": [L["s"], L["p"]]}, before_asset_id=L["r"])) == {"matched": 2, "changed": 2, "skipped": 0}
    assert await order() == [L["q"], L["s"], L["p"], L["r"]]
    assert counts(await change("bob", action="move", selection={"asset_ids": [L["q"]]}, before_asset_id=None)) == {"matched": 1, "changed": 1, "skipped": 0}
    assert await order() == [L["s"], L["p"], L["r"], L["q"]]
    for bad in (
        {"action": "move", "selection": {"asset_ids": [L["q"]]}, "before_asset_id": L["q"]},  # before itself
        {"action": "move", "selection": {"asset_ids": [L["q"]]}, "before_asset_id": 987654},  # not in the set
        {"action": "move", "selection": {"filter": {"taken_from": "2010-01-01"}}},  # move needs ids
        {"action": "add", "selection": {"asset_ids": [L["q"]]}, "before_asset_id": L["p"]},
        {"action": "copy", "selection": {"asset_ids": [L["q"]]}},
    ):
        assert (await client.post(base, headers=H(users, "bob"), json=bad)).status_code == 422, bad
    assert (await client.post(base, headers=H(users, "bob"), json={"action": "add", "selection": {"asset_ids": [987654]}})).status_code == 404
    # a cover must be in the set, and leaves with its photo
    assert (await client.patch(f"/sets/{s['id']}", headers=H(users, "ann"), json={"revision": 1, "cover_asset_id": 987654})).status_code == 422
    cover = await client.patch(f"/sets/{s['id']}", headers=H(users, "ann"), json={"revision": 1, "cover_asset_id": L["p"]})
    assert cover.json()["cover_asset_id"] == L["p"]
    assert counts(await change("bob", action="remove", selection={"asset_ids": [L["p"], L["r"], L["q"]]})) == {"matched": 3, "changed": 3, "skipped": 0}
    assert counts(await change("bob", action="remove", selection={"asset_ids": [L["p"]]})) == {"matched": 1, "changed": 0, "skipped": 1}
    after = (await client.get(f"/sets/{s['id']}", headers=H(users, "ann"))).json()
    assert after["cover_asset_id"] is None and after["asset_count"] == 1
    # by filter
    added = await change("ann", action="add", selection={"filter": {"taken_from": "2010-03-01", "taken_to": "2010-03-04"}})
    assert added["matched"] == 4 and added["changed"] == 3  # the fourth is in the set already
    cleared = await client.patch(f"/sets/{s['id']}", headers=H(users, "ann"), json={"revision": after["revision"], "cover_asset_id": None})
    assert cleared.status_code == 200 and cleared.json()["cover_asset_id"] is None
    assert (await client.delete(f"/sets/{s['id']}", headers=H(users, "ann"), params={"revision": cleared.json()["revision"]})).status_code == 200


async def test_adding_to_a_set_does_not_bump_its_revision(client, users, lib):
    s = await new_set(client, users, "ann", "rev")
    await client.post(f"/sets/{s['id']}/items", headers=H(users, "bob"), json={"action": "add", "selection": {"asset_ids": [lib["p"]]}})
    r = await client.patch(f"/sets/{s['id']}", headers=H(users, "ann"), json={"revision": 1, "name": "still revision one"})
    assert r.status_code == 200


# ---------------------------------------------------------------- Saved views


async def test_saved_views(client, users, lib):
    t = await make_tag(client, users, "view-tag")
    f = {"tag_ids": [t["id"]], "taken_from": "2010-01-01", "favourite": True}
    r = await client.post("/saved-views", headers=H(users, "ann"), json={"name": "Mine", "filter": f})
    assert r.status_code == 201
    mine = r.json()
    assert mine["visibility"] == "private" and mine["sort"] == "taken_desc" and mine["filter"] == f and mine["revision"] == 1
    from backend.api.filters import AssetFilter
    AssetFilter.model_validate(mine["filter"])
    shared = (await client.post("/saved-views", headers=H(users, "ann"), json={"name": "Ours", "visibility": "shared", "filter": {}, "sort": "name_asc"})).json()
    assert shared["filter"] == {} and shared["sort"] == "name_asc"
    for who, want in (("ann", ["Mine", "Ours"]), ("bob", ["Ours"]), ("root", ["Ours"])):
        got = [v["name"] for v in (await client.get("/saved-views", headers=H(users, who))).json()["items"]]
        assert got == want, who
    for who in ("bob", "root"):
        assert (await client.patch(f"/saved-views/{mine['id']}", headers=H(users, who), json={"revision": 1, "name": "x"})).status_code == 404
        assert (await client.delete(f"/saved-views/{mine['id']}", headers=H(users, who), params={"revision": 1})).status_code == 404
    assert (await client.patch(f"/saved-views/{shared['id']}", headers=H(users, "bob"), json={"revision": 1, "name": "x"})).status_code == 403
    assert (await client.delete(f"/saved-views/{shared['id']}", headers=H(users, "bob"), params={"revision": 1})).status_code == 403
    r = await client.patch(f"/saved-views/{shared['id']}", headers=H(users, "root"), json={"revision": 1, "filter": {"min_rating": 4}, "sort": "taken_asc"})
    assert r.status_code == 200 and r.json()["filter"] == {"min_rating": 4} and r.json()["sort"] == "taken_asc" and r.json()["revision"] == 2
    stale = await client.patch(f"/saved-views/{shared['id']}", headers=H(users, "ann"), json={"revision": 1, "name": "x"})
    assert (stale.status_code, stale.json()["details"]["current_revision"]) == (409, 2)
    for bad in (
        {"name": "x", "filter": {"nope": 1}},  # not an AssetFilter
        {"name": "x", "filter": {"min_rating": 9}},
        {"name": "x", "filter": {"bbox": [1, 2, 3]}},
        {"name": "x", "filter": {}, "sort": "set_order"},  # cannot be saved
        {"name": "x"},
        {"name": " ", "filter": {}},
    ):
        assert (await client.post("/saved-views", headers=H(users, "ann"), json=bad)).status_code == 422, bad
    assert (await client.patch(f"/saved-views/{mine['id']}", headers=H(users, "ann"), json={"revision": 1, "filter": {"x": 1}})).status_code == 422
    assert (await client.delete(f"/saved-views/{mine['id']}", headers=H(users, "ann"), params={"revision": 2})).status_code == 409
    assert (await client.delete(f"/saved-views/{mine['id']}", headers=H(users, "ann"), params={"revision": 1})).status_code == 200
    assert (await client.delete(f"/saved-views/{shared['id']}", headers=H(users, "root"), params={"revision": 2})).status_code == 200


# ---------------------------------------------------------------- Body size limit


async def test_request_body_limit(client, users, settings, engine):
    h = {**H(users, "ann"), "Content-Type": "application/json"}
    limit = settings.max_body_bytes
    pad = json.dumps({"name": "x" * (limit + 10)})
    r = await client.post("/tags", headers=h, content=pad)
    assert (r.status_code, r.json()["code"]) == (413, "payload_too_large")

    async def chunks():  # no Content-Length: the bytes are counted as they arrive
        yield b'{"name": "'
        for _ in range(limit // 4096 + 2):
            yield b"y" * 4096
        yield b'"}'

    r = await client.post("/tags", headers=h, content=chunks())
    assert (r.status_code, r.json()["code"]) == (413, "payload_too_large")
    ok = await client.post("/tags", headers=h, content=json.dumps({"name": "small body"}))
    assert ok.status_code in (200, 201)
    async with engine.connect() as conn:
        n = (await conn.execute(text("SELECT count(*) FROM tags WHERE name LIKE 'xxxx%' OR name LIKE 'yyyy%'"))).scalar_one()
    assert n == 0


# ---------------------------------------------------------------- Events


async def collect(sub, wanted, wait=1.5):
    """Events of the given types that arrive within `wait` seconds."""
    got = []
    loop = asyncio.get_running_loop()
    end = loop.time() + wait
    while (left := end - loop.time()) > 0:
        try:
            message = json.loads(await asyncio.wait_for(sub.queue.get(), left))
        except TimeoutError:
            break
        if message["type"] in wanted:
            got.append(message)
    return got


@pytest.fixture
def listeners(app, users):
    subs = {n: app.state.hub.subscribe(users[n][0], n == "root") for n in ("root", "ann", "bob")}
    yield subs
    for sub in subs.values():
        app.state.hub.unsubscribe(sub)


async def test_set_events_go_to_everyone(client, users, lib, listeners):
    h = H(users, "ann")
    s = await new_set(client, users, "ann", "evt")
    got = {n: await collect(sub, {"set.changed"}, 0.7) for n, sub in listeners.items()}
    assert all([e["data"] for e in got[n]] == [{"set_id": s["id"], "change": "details"}] for n in got)
    await client.post(f"/sets/{s['id']}/items", headers=h, json={"action": "add", "selection": {"asset_ids": [lib["p"]]}})
    got = {n: await collect(sub, {"set.changed"}, 0.7) for n, sub in listeners.items()}
    assert all([e["data"]["change"] for e in got[n]] == ["items"] for n in got)
    # any member may rename it; everybody hears it
    r = await client.patch(f"/sets/{s['id']}", headers=H(users, "bob"), json={"revision": 1, "name": "x"})
    assert r.status_code == 200
    got = {n: await collect(sub, {"set.changed"}, 0.7) for n, sub in listeners.items()}
    assert all(len(got[n]) == 1 for n in got)
    # a no-change request and a refused request send nothing
    await client.post(f"/sets/{s['id']}/items", headers=h, json={"action": "add", "selection": {"asset_ids": [lib["p"]]}})
    await client.patch(f"/sets/{s['id']}", headers=H(users, "bob"), json={"revision": 1, "name": "y"})  # stale
    for sub in listeners.values():
        assert await collect(sub, {"set.changed", "asset.changed"}, 0.5) == []
    await client.delete(f"/sets/{s['id']}", headers=h, params={"revision": 2})
    got = {n: await collect(sub, {"set.changed"}, 0.7) for n, sub in listeners.items()}
    assert all([e["data"]["change"] for e in got[n]] == ["deleted"] for n in got)


async def test_asset_events_and_resync(client, users, lib, listeners, monkeypatch):
    t = await make_tag(client, users, "evt-tag")
    h = H(users, "ann")
    await collect(listeners["bob"], {"x"}, 0.3)
    await client.post("/assets/bulk-tags", headers=h, json={"selection": {"asset_ids": [lib["p"], lib["q"]]}, "add_tag_ids": [t["id"]]})
    for sub in listeners.values():  # everybody, the person who made the change included
        got = await collect(sub, {"asset.changed", "resync"}, 0.7)
        assert [e["data"] for e in got] == [{"asset_ids": [lib["p"], lib["q"]], "aspects": ["tags"]}]
    await client.post("/assets/bulk-tags", headers=h, json={"selection": {"asset_ids": [lib["p"], lib["q"]]}, "add_tag_ids": [t["id"]]})
    assert await collect(listeners["bob"], {"asset.changed", "resync"}, 0.5) == []  # nothing changed
    await client.post("/assets/bulk-tags", headers=h, json={"selection": {"asset_ids": [lib["p"]]}, "remove_tag_ids": [t["id"]], "dry_run": True})
    assert await collect(listeners["bob"], {"asset.changed", "resync"}, 0.5) == []  # a dry run changes nothing
    monkeypatch.setattr(events, "MAX_LISTED_ASSETS", 1)  # "more than 200" in the real server
    await client.post("/assets/bulk-tags", headers=h, json={"selection": {"asset_ids": [lib["r"], lib["s"]]}, "add_tag_ids": [t["id"]]})
    got = await collect(listeners["bob"], {"asset.changed", "resync"}, 0.7)
    assert [(e["type"], e["data"]) for e in got] == [("resync", {"reason": "bulk_change"})]
    monkeypatch.undo()
    for sub in listeners.values():
        await collect(sub, {"x"}, 0.3)
    r = await client.patch(f"/tags/{t['id']}", headers=h, json={"revision": 1, "name": "evt-tag-renamed"})
    assert r.status_code == 200
    got = await collect(listeners["root"], {"asset.changed", "resync"}, 0.7)
    assert [e["data"]["aspects"] for e in got] == [["tags"]] and len(got[0]["data"]["asset_ids"]) == 4


async def test_bulk_tags_queue_xmp_jobs_once_per_photo(client, users, lib, engine):
    t = await make_tag(client, users, "xmp-tag")
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'write_xmp'"))
    body = {"selection": {"asset_ids": [lib["p"], lib["q"]]}, "add_tag_ids": [t["id"]]}
    await client.post("/assets/bulk-tags", headers=H(users, "ann"), json={**body, "dry_run": True})
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'write_xmp' AND asset_id = :a"), {"a": lib["p"]})).scalar_one() == 0
    await client.post("/assets/bulk-tags", headers=H(users, "ann"), json=body)
    async with engine.connect() as conn:
        n = (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'write_xmp' AND asset_id = ANY(CAST(:a AS bigint[]))"),
                                {"a": [lib["p"], lib["q"]]})).scalar_one()
    assert n == 2


# ---------------------------------------------------------------- Unreadable photos, limits per route


async def test_unreadable_filter_and_image_answer(client, users, lib, engine):
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE assets SET read_error = 'corrupt_image' WHERE id = :i"), {"i": lib["s"]})
    try:
        assert await ids_for(client, users, unreadable=True) == {lib["s"]}
        assert lib["s"] in await ids_for(client, users, unreadable=False)  # false: no condition
        r = await client.post("/assets/query", headers=H(users, "ann"), json={"filter": {"unreadable": True}})
        assert r.json()["items"][0]["read_error"] == "corrupt_image"
        assert (await client.get(f"/assets/{lib['p']}", headers=H(users, "ann"))).json()["read_error"] is None
        for variant in ("thumb", "preview", "full"):
            r = await client.get(f"/assets/{lib['s']}/image", headers=H(users, "ann"), params={"variant": variant})
            assert (r.status_code, r.json()["code"]) == (404, "image_unreadable"), variant
        r = await client.get(f"/assets/{lib['s']}/image", headers=H(users, "ann"), params={"variant": "original"})
        assert r.json()["code"] == "file_missing"  # the original is tried; this test has no file
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE assets SET read_error = NULL WHERE id = :i"), {"i": lib["s"]})


def test_body_limits_per_route():
    from backend.api.limits import DERIVED_BYTES, WORKER_BYTES, limit_for

    mib = 1024 * 1024
    assert limit_for("/api/v1/tags", mib) == mib
    assert limit_for("/api/v1/worker/face-embeddings", mib) == WORKER_BYTES == 8 * mib
    assert limit_for("/api/v1/assets/7/derived", mib) == DERIVED_BYTES == 500 * mib
    assert limit_for("/api/v1/assets/7/derived/x", mib) == mib
