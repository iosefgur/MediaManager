"""Hidden originals (docs/openapi.yaml, "Hidden originals"): nothing in an [Originals] folder, and no
photo that has only such files, reaches a member. Synthetic data only."""

from datetime import datetime

import pytest
from sqlalchemy import text

from backend.api.tests.test_assets import asset, folder


def H(users, name):
    return users[name][1]


async def add_file(conn, asset_id, folder_id, name, status="present", size=100):
    await conn.execute(
        text(
            "INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, status,"
            " missing_since) SELECT :a, f.id, f.relative_path, :n, :s, 1, :st,"
            " CASE WHEN CAST(:st AS text) = 'missing' THEN now() END FROM folders f WHERE f.id = :f"
        ),
        {"a": asset_id, "f": folder_id, "n": name, "s": size, "st": status},
    )


@pytest.fixture(scope="module")
async def hl(engine, users):
    """HidTest/{a.jpg, Sub/b.jpg, [Originals]/o.jpg, Sub/[Originals]/p.jpg}, plus linked photos."""
    ids = {}
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        top = await folder(conn, root, "HidTest")
        sub = await folder(conn, top, "Sub")
        orig = await folder(conn, top, "[Originals]")
        sub_orig = await folder(conn, sub, "[ORIGINALS]")  # any case
        deep = await folder(conn, orig, "deeper")
        ids.update(root=root, top=top, sub=sub, f_orig=orig, f_sub_orig=sub_orig, f_deep=deep)
        when = datetime(2011, 5, 5, 10, 0)
        ids["vis"], _ = await asset(conn, top, "a.jpg", when)
        ids["vis_b"], _ = await asset(conn, sub, "b.jpg", when)
        # an original and its edit: the original is hidden, the edit is not
        ids["orig"], _ = await asset(conn, orig, "e.jpg", when)
        ids["edit"], _ = await asset(conn, top, "e.jpg", when, derived_from=ids["orig"])
        # a hidden photo made from a visible one, and one that is deeper in a hidden folder
        ids["kid"], _ = await asset(conn, sub_orig, "k.jpg", when, derived_from=ids["vis"])
        ids["deep"], _ = await asset(conn, deep, "d.jpg", when)
        # one photo with a visible copy and a hidden copy; one with two visible copies
        ids["both"], _ = await asset(conn, top, "both.jpg", when)
        await add_file(conn, ids["both"], orig, "both.jpg")
        ids["twice"], _ = await asset(conn, top, "twice.jpg", when)
        await add_file(conn, ids["twice"], sub, "twice2.jpg")
        # a photo whose only visible file is missing but whose hidden file is present
        ids["lost"], _ = await asset(conn, top, "lost.jpg", when, status="missing")
        await add_file(conn, ids["lost"], orig, "lost.jpg")
        await conn.execute(text("INSERT INTO tags (name) VALUES ('hid-tag')"))
        ids["tag"] = (await conn.execute(text("SELECT id FROM tags WHERE name = 'hid-tag'"))).scalar_one()
        for name in ("vis", "orig", "deep"):
            await conn.execute(
                text("INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (:a, :t, 'rule', 'auto')"),
                {"a": ids[name], "t": ids["tag"]},
            )
    yield ids
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM tags WHERE name = 'hid-tag'"))
        await conn.execute(text("DELETE FROM jobs"))
        await conn.execute(text("DELETE FROM fs_batches"))
        names = ("vis", "vis_b", "orig", "edit", "kid", "deep", "both", "twice", "lost")
        await conn.execute(text("UPDATE assets SET derived_from_id = NULL, derivation_kind = NULL WHERE id = ANY(CAST(:i AS bigint[]))"),
                           {"i": [ids[n] for n in names]})
        await conn.execute(text("DELETE FROM asset_files WHERE asset_id = ANY(CAST(:i AS bigint[]))"),
                           {"i": [ids[n] for n in names]})
        await conn.execute(text("DELETE FROM assets WHERE id = ANY(CAST(:i AS bigint[]))"),
                           {"i": [ids[n] for n in names]})
        await conn.execute(text("DELETE FROM folders WHERE id = ANY(CAST(:i AS bigint[]))"),
                           {"i": [ids[n] for n in ("f_deep", "f_sub_orig", "f_orig", "sub", "top")]})


async def query(client, headers, **filter):
    r = await client.post("/assets/query", headers=headers, json={"filter": filter, "limit": 500})
    assert r.status_code == 200, r.text
    return {i["id"] for i in r.json()["items"]}


MINE = ("vis", "vis_b", "orig", "edit", "kid", "deep", "both", "twice", "lost")


async def test_generated_columns_know_about_hidden_folders(engine, hl):
    async with engine.connect() as conn:
        rows = dict((await conn.execute(text(
            "SELECT id, in_originals FROM folders WHERE id = ANY(CAST(:i AS bigint[]))"),
            {"i": [hl[n] for n in ("top", "sub", "f_orig", "f_sub_orig", "f_deep")]})).all())
    assert [rows[hl[n]] for n in ("top", "sub", "f_orig", "f_sub_orig", "f_deep")] == [False, False, True, True, True]


async def test_query_leaves_hidden_photos_out(client, users, hl):
    inside = await query(client, H(users, "ann"), folder_id=hl["top"])
    assert inside == {hl[n] for n in ("vis", "vis_b", "edit", "both", "twice")}
    # no hidden photo anywhere, whatever the filter
    everything = await query(client, H(users, "ann"))
    assert everything.isdisjoint({hl[n] for n in ("orig", "kid", "deep")})
    # a hidden folder is empty, with or without subfolders
    assert await query(client, H(users, "bob"), folder_id=hl["f_orig"]) == set()
    assert await query(client, H(users, "bob"), folder_id=hl["f_orig"], include_subfolders=False) == set()
    assert await query(client, H(users, "bob"), tag_ids=[hl["tag"]]) == {hl["vis"]}


async def test_the_admin_sees_hidden_photos_only_with_versions_all(client, users, hl):
    root = H(users, "root")
    assert hl["orig"] not in await query(client, root)
    seen = await query(client, root, folder_id=hl["top"], versions="all")
    assert {hl[n] for n in ("orig", "kid", "deep", "both")} <= seen
    r = await client.post("/assets/query", headers=H(users, "ann"), json={"filter": {"versions": "all"}})
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    r = await client.post("/assets/timeline", headers=H(users, "ann"), json={"filter": {"versions": "all"}, "group_by": "year"})
    assert r.status_code == 403
    r = await client.post("/assets/bulk-tags", headers=H(users, "ann"), json={
        "selection": {"filter": {"folder_id": hl["top"], "versions": "all"}}, "add_tag_ids": [hl["tag"]]})
    assert r.status_code == 403


async def test_missing_with_latest_needs_a_visible_file_and_no_present_visible_one(client, users, hl):
    mine = {hl[n] for n in MINE}
    got = (await query(client, H(users, "ann"), missing=True)) & mine
    assert got == {hl["lost"]}  # its hidden copy does not make it present
    assert (await query(client, H(users, "ann"), missing=True, folder_id=hl["top"])) & mine == {hl["lost"]}
    assert (await query(client, H(users, "ann"), missing=True, folder_id=hl["f_orig"])) & mine == set()
    assert hl["lost"] not in await query(client, H(users, "ann"))
    # with versions=all the old meaning stays: no present file anywhere
    assert (await query(client, H(users, "root"), missing=True, versions="all")) & mine == set()


async def test_timeline_counts_leave_hidden_out(client, users, hl):
    def total(body):
        return sum(b["count"] for b in body["buckets"])

    f = {"folder_id": hl["top"]}
    r = await client.post("/assets/timeline", headers=H(users, "ann"), json={"filter": f, "group_by": "year"})
    assert total(r.json()) == 5
    r = await client.post("/assets/timeline", headers=H(users, "root"),
                          json={"filter": {**f, "versions": "all"}, "group_by": "year"})
    assert total(r.json()) == 9  # every photo below HidTest with a present file, hidden ones too


async def test_get_asset_hides_hidden_photos_and_links(client, users, hl):
    ann, root = H(users, "ann"), H(users, "root")
    for name in ("orig", "kid", "deep"):
        assert (await client.get(f"/assets/{hl[name]}", headers=ann)).status_code == 404, name
        assert (await client.get(f"/assets/{hl[name]}", headers=root)).status_code == 404, name  # latest is the default
        assert (await client.get(f"/assets/{hl[name]}", headers=root, params={"versions": "all"})).status_code == 200
    r = await client.get(f"/assets/{hl['vis']}", headers=ann, params={"versions": "all"})
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    # an edit made from a hidden original: the link is gone for members, kept for the admin's check
    d = (await client.get(f"/assets/{hl['edit']}", headers=ann)).json()
    assert d["relations"]["derived_from_id"] is None and d["relations"]["derivation_kind"] is None
    d = (await client.get(f"/assets/{hl['edit']}", headers=root, params={"versions": "all"})).json()
    assert (d["relations"]["derived_from_id"], d["relations"]["derivation_kind"]) == (hl["orig"], "earlier_edit")
    # a photo with a hidden child: derived_ids leaves it out
    d = (await client.get(f"/assets/{hl['vis']}", headers=ann)).json()
    assert d["relations"]["derived_ids"] == []
    d = (await client.get(f"/assets/{hl['vis']}", headers=root, params={"versions": "all"})).json()
    assert d["relations"]["derived_ids"] == [hl["kid"]]
    # files: the hidden copy is not listed
    d = (await client.get(f"/assets/{hl['both']}", headers=ann)).json()
    assert [f["file_name"] for f in d["files"]] == ["both.jpg"] and all("[Originals]" not in f["relative_path"] for f in d["files"])
    d = (await client.get(f"/assets/{hl['both']}", headers=root, params={"versions": "all"})).json()
    assert len(d["files"]) == 2


async def test_image_and_state_of_hidden_photos(client, users, hl):
    ann, root = H(users, "ann"), H(users, "root")
    r = await client.get(f"/assets/{hl['orig']}/image", headers=ann, params={"variant": "original"})
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    r = await client.get(f"/assets/{hl['orig']}/image", headers=root, params={"variant": "original"})
    assert r.json()["code"] == "file_missing"  # the admin may reach it; this test has no file on disk
    r = await client.put(f"/assets/{hl['orig']}/my-state", headers=ann, json={"rating": 3, "is_favourite": False})
    assert r.status_code == 404
    # a member cannot name a hidden photo in a selection either
    r = await client.post("/assets/bulk-tags", headers=ann, json={
        "selection": {"asset_ids": [hl["vis"], hl["orig"]]}, "add_tag_ids": [hl["tag"]]})
    assert r.status_code == 404
    r = await client.post("/sets", headers=ann, json={"name": "hid-set"})
    s = r.json()
    r = await client.post(f"/sets/{s['id']}/items", headers=ann, json={"action": "add", "selection": {"asset_ids": [hl["deep"]]}})
    assert r.status_code == 404
    await client.delete(f"/sets/{s['id']}", headers=ann, params={"revision": 1})


async def test_duplicates_count_visible_files_only(client, users, hl):
    r = await client.get("/duplicates", headers=H(users, "ann"), params={"limit": 500})
    by_asset = {i["asset"]["id"]: i["files"] for i in r.json()["items"]}
    assert hl["twice"] in by_asset and len(by_asset[hl["twice"]]) == 2
    assert hl["both"] not in by_asset  # one visible copy and one hidden: not a duplicate
    assert all("[Originals]" not in f["relative_path"] for files in by_asset.values() for f in files)


async def test_tag_counts_leave_hidden_photos_out(client, users, hl):
    r = await client.get("/tags", headers=H(users, "ann"), params={"q": "hid-tag"})
    assert [t["asset_count"] for t in r.json()["items"]] == [1]  # vis only; orig and deep are hidden


async def test_folders_list_totals_and_hide_hidden_ones(client, users, hl):
    ann = H(users, "ann")
    top = next(f for f in (await client.get("/folders", headers=ann, params={"parent_id": hl["root"]})).json()["items"]
               if f["name"] == "HidTest")
    # visible present files below: a, e (edit), both, twice (4 directly) + b, twice2 in Sub = 6 files of 100 bytes
    # ("lost" is missing; its hidden copy and everything in [Originals] folders are not counted)
    assert top["folder_count"] == 1  # Sub; [Originals] is not a folder for clients
    assert top["total_file_count"] == 6 and top["total_bytes"] == 600
    assert top["asset_count"] == 4  # a, e, both, twice each once; the missing one does not count
    sub = (await client.get("/folders", headers=ann, params={"parent_id": hl["top"]})).json()["items"]
    assert [(f["name"], f["folder_count"], f["asset_count"], f["total_file_count"], f["total_bytes"]) for f in sub] == [
        ("Sub", 0, 2, 2, 200)]  # b.jpg and twice2.jpg; the folder below Sub is hidden
    for hidden in ("f_orig", "f_sub_orig", "f_deep"):
        r = await client.get("/folders", headers=ann, params={"parent_id": hl[hidden]})
        assert (r.status_code, r.json()["code"]) == (404, "not_found"), hidden
    # sorted by name, ignoring case
    names = [f["name"] for f in (await client.get("/folders", headers=ann, params={"parent_id": hl["root"]})).json()["items"]]
    assert names == sorted(names, key=str.lower)


async def test_folders_list_has_every_required_key_of_the_schema(client, users, hl):
    from pathlib import Path

    import yaml

    spec = yaml.safe_load((Path(__file__).parents[3] / "docs" / "openapi.yaml").read_text(encoding="utf-8"))
    required = set(spec["components"]["schemas"]["Folder"]["required"])
    items = (await client.get("/folders", headers=H(users, "ann"))).json()["items"]
    assert items
    for f in items:
        assert required <= set(f), required - set(f)
        assert isinstance(f["total_local_file_count"], int) and isinstance(f["total_local_bytes"], int)


async def test_a_folder_total_counts_a_photo_with_two_copies_twice(client, users, hl):
    ann = H(users, "ann")
    top = next(f for f in (await client.get("/folders", headers=ann, params={"parent_id": hl["root"]})).json()["items"]
               if f["name"] == "HidTest")
    photos = await query(client, ann, folder_id=hl["top"])
    assert top["total_file_count"] == 6 and len(photos) == 5  # `twice` has two files


async def test_moving_into_a_hidden_folder_is_refused(client, users, hl, engine, settings):
    admin = H(users, "root")
    async with engine.connect() as conn:
        f = (await conn.execute(text(
            "SELECT id, revision FROM asset_files WHERE asset_id = :a AND NOT in_originals"), {"a": hl["vis"]})).one()
    move = {"file_id": f.id, "revision": f.revision}
    client._transport.app.state.settings = settings.model_copy(update={"library_writable": True})
    try:
        r = await client.post("/file-moves", headers=admin, json={"moves": [{**move, "folder_id": hl["f_orig"]}]})
        assert (r.status_code, r.json()["code"]) == (404, "not_found")
        r = await client.post("/file-moves", headers=admin, json={"moves": [{**move, "folder_id": hl["f_deep"]}]})
        assert r.status_code == 404
        r = await client.post("/file-moves", headers=admin, json={"moves": [{**move, "folder_id": hl["sub"], "new_name": "moved.jpg"}]})
        assert r.status_code == 202
        body = r.json()
        # the batch was created with the job, in the same request
        async with engine.connect() as conn:
            batch = (await conn.execute(text(
                "SELECT action, job_id, requested_by FROM fs_batches WHERE id = :b"), {"b": body["batch_id"]})).one()
        assert (batch.action, batch.job_id, batch.requested_by) == ("move", body["job_id"], users["root"][0])
    finally:
        client._transport.app.state.settings = settings


async def test_searching_and_listing_never_return_hidden_ids(client, users, hl):
    """Every listing a member can call, over this data: no hidden id in any answer."""
    ann = H(users, "ann")
    hidden = {hl[n] for n in ("orig", "kid", "deep")}
    page = (await client.post("/assets/query", headers=ann, json={"limit": 500})).json()
    assert hidden.isdisjoint(i["id"] for i in page["items"])
    dups = (await client.get("/duplicates", headers=ann, params={"limit": 500})).json()
    assert hidden.isdisjoint(i["asset"]["id"] for i in dups["items"])
    saved = await client.post("/saved-views", headers=ann, json={"name": "hv", "filter": {"versions": "all"}})
    assert saved.status_code == 422  # a saved view cannot keep versions: all
