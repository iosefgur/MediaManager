import io
import os

import pytest
from PIL import Image
from sqlalchemy import text


async def folder(conn, parent_id, name):
    parent = (await conn.execute(text("SELECT relative_path FROM folders WHERE id = :i"), {"i": parent_id})).scalar_one()
    return (
        await conn.execute(
            text("INSERT INTO folders (parent_id, parent_path, name) VALUES (:p, :pp, :n) RETURNING id"),
            {"p": parent_id, "pp": parent, "n": name},
        )
    ).scalar_one()


async def asset(conn, folder_id, name, taken=None, precision="second", lat=None, lon=None, status="present",
                camera=None, derived_from=None, size=100):
    h = os.urandom(32)
    aid = (
        await conn.execute(
            text(
                "INSERT INTO assets (content_hash, byte_size, mime_type, camera_model, derived_from_id, derivation_kind)"
                " VALUES (:h, :s, 'image/jpeg', :c, CAST(:d AS bigint), CASE WHEN CAST(:d AS bigint) IS NULL THEN NULL ELSE 'earlier_edit' END)"
                " RETURNING id"
            ),
            {"h": h, "s": size, "c": camera, "d": derived_from},
        )
    ).scalar_one()
    await conn.execute(
        text(
            "INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, status, missing_since)"
            " SELECT :a, f.id, f.relative_path, :n, 100, 1, :st, CASE WHEN CAST(:st AS text) = 'missing' THEN now() END"
            " FROM folders f WHERE f.id = :f"
        ),
        {"a": aid, "f": folder_id, "n": name, "st": status},
    )
    if taken:
        await conn.execute(
            text("INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (:a, 'exif', :t, :p)"),
            {"a": aid, "t": taken, "p": precision},
        )
    if lat is not None:
        await conn.execute(
            text("INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (:a, 'exif_gps', :la, :lo, 'auto')"),
            {"a": aid, "la": lat, "lo": lon},
        )
    return aid, h


@pytest.fixture(scope="module")
async def library(engine, users):
    from datetime import datetime

    ids = {}
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        y2014 = await folder(conn, root, "2014")
        jul = await folder(conn, y2014, "07")
        orig = await folder(conn, jul, "[Originals]")
        other = await folder(conn, root, "Misc")
        ids.update(root=root, y2014=y2014, jul=jul, orig=orig, other=other)
        ids["a"], ids["a_hash"] = await asset(conn, jul, "a.jpg", datetime(2014, 7, 19, 10, 0), lat=32.8, lon=34.9, camera="Canon X")
        ids["b"], _ = await asset(conn, jul, "b.jpg", datetime(2014, 7, 20, 9, 0))
        ids["c"], _ = await asset(conn, other, "c.jpg", datetime(2015, 1, 1, 0, 0), precision="year")
        ids["d"], _ = await asset(conn, other, "d.jpg")  # undated
        ids["gone"], _ = await asset(conn, other, "gone.jpg", datetime(2014, 7, 21, 9, 0), status="missing")
        ids["orig_a"], _ = await asset(conn, orig, "e.jpg", datetime(2014, 7, 22, 9, 0))
        ids["edit_a"], _ = await asset(conn, jul, "e.jpg", datetime(2014, 7, 22, 9, 0), derived_from=ids["orig_a"])
        await conn.execute(text("INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
                                " SELECT :a, id, relative_path, 'copy_of_a.jpg', 100, 1 FROM folders WHERE id = :f"),
                           {"a": ids["a"], "f": other})
        ann = users["ann"][0]
        await conn.execute(text("INSERT INTO sets (owner_id, name) VALUES (:o, 'priv') RETURNING id"), {"o": ann})
        ids["priv"] = (await conn.execute(text("SELECT id FROM sets WHERE name = 'priv'"))).scalar_one()
        await conn.execute(text("INSERT INTO sets (owner_id, name) VALUES (:o, 'shared')"), {"o": ann})
        ids["shared"] = (await conn.execute(text("SELECT id FROM sets WHERE name = 'shared'"))).scalar_one()
        for set_id, position, asset_id in ((ids["shared"], 2, ids["a"]), (ids["shared"], 1, ids["c"]), (ids["priv"], 1, ids["b"])):
            await conn.execute(text("INSERT INTO set_items (set_id, asset_id, position, added_by) VALUES (:s, :a, :p, :u)"),
                               {"s": set_id, "a": asset_id, "p": position, "u": ann})
        await conn.execute(text("INSERT INTO tags (name) VALUES ('beach'), ('boat')"))
        ids["beach"] = (await conn.execute(text("SELECT id FROM tags WHERE name = 'beach'"))).scalar_one()
        ids["boat"] = (await conn.execute(text("SELECT id FROM tags WHERE name = 'boat'"))).scalar_one()
        for tag, asset_id, status in ((ids["beach"], ids["a"], "auto"), (ids["boat"], ids["a"], "rejected"), (ids["beach"], ids["b"], "auto")):
            await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (:a, :t, 'rule', 'auto')"),
                               {"a": asset_id, "t": tag})
            if status == "rejected":
                await conn.execute(text("UPDATE asset_tags SET source = 'human', status = 'rejected', decided_by = :u, decided_at = now()"
                                        " WHERE asset_id = :a AND tag_id = :t"), {"a": asset_id, "t": tag, "u": ann})
    return ids


async def query(client, headers, **body):
    r = await client.post("/assets/query", headers=headers, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def ids_of(page):
    return [i["id"] for i in page["items"]]


async def test_default_hides_missing_and_hidden_originals(client, users, library):
    L = library
    page = await query(client, users["ann"][1], limit=500)
    got = ids_of(page)
    assert L["gone"] not in got and L["orig_a"] not in got
    assert got[:2] == [L["c"], L["edit_a"]] or L["c"] in got
    assert got[-1] == L["d"]  # undated last
    assert set(got) == {L["a"], L["b"], L["c"], L["d"], L["edit_a"]}
    allv = ids_of(await query(client, users["root"][1], filter={"versions": "all"}, limit=500))
    assert L["orig_a"] in allv and L["gone"] not in allv
    assert ids_of(await query(client, users["ann"][1], filter={"missing": True})) == [L["gone"]]


async def test_sort_orders_and_paging_cover_everything(client, users, library):
    h = users["ann"][1]
    for sort in ("taken_desc", "taken_asc", "added_desc", "name_asc"):
        everything = ids_of(await query(client, h, sort=sort, limit=500))
        paged, cursor = [], None
        for _ in range(10):
            page = await query(client, h, sort=sort, limit=2, cursor=cursor)
            paged += ids_of(page)
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert paged == everything, sort
    asc = ids_of(await query(client, h, sort="taken_asc", limit=500))
    assert asc[-1] == library["d"]  # undated come last in both directions


async def test_cursor_is_validated(client, users, library):
    h = users["ann"][1]
    page = await query(client, h, limit=1)
    cursor = page["next_cursor"]
    for bad in ("garbage", cursor[:-3], "e30"):
        r = await client.post("/assets/query", headers=h, json={"cursor": bad})
        assert (r.status_code, r.json()["code"]) == (422, "invalid_cursor"), bad
    r = await client.post("/assets/query", headers=h, json={"cursor": cursor, "sort": "name_asc", "limit": 1})
    assert r.json()["code"] == "invalid_cursor"  # parameters changed
    r = await client.post("/assets/query", headers=users["bob"][1], json={"cursor": cursor, "limit": 1})
    assert r.json()["code"] == "invalid_cursor"


async def test_filters(client, users, library):
    L, h = library, users["ann"][1]

    async def q(**f):
        return set(ids_of(await query(client, h, filter=f, limit=500)))

    assert await q(taken_from="2014-07-20", taken_to="2014-07-20") == {L["b"]}
    assert await q(taken_to="2014-07-19") == {L["a"]}
    assert await q(undated=True) == {L["d"]}
    assert await q(folder_id=L["jul"]) == {L["a"], L["b"], L["edit_a"]}
    assert await q(folder_id=L["y2014"]) == {L["a"], L["b"], L["edit_a"]}
    assert await q(folder_id=L["y2014"], include_subfolders=False) == set()
    assert await q(folder_id=L["other"]) == {L["c"], L["d"], L["a"]}  # a has a second copy here
    assert await q(set_id=L["shared"]) == {L["a"], L["c"]}
    assert await q(tag_ids=[L["beach"]]) == {L["a"], L["b"]}
    assert await q(tag_ids=[L["beach"], L["boat"]]) == set()  # rejected tags do not count
    assert await q(has_location=True) == {L["a"]}
    assert await q(has_location=False) == {L["b"], L["c"], L["d"], L["edit_a"]}
    assert await q(bbox=[34, 32, 35, 33]) == {L["a"]}
    assert await q(bbox=[10, 32, 20, 33]) == set()
    assert await q(bbox=[170, 0, -170, 90]) == set()  # crosses the date line
    assert await q(camera_model="canon x") == {L["a"]}
    assert await q(favourite=True) == set()
    assert await q(set_id=L["shared"], tag_ids=[L["beach"]]) == {L["a"]}


async def test_every_set_is_visible_to_everyone(client, users, library):
    for name, code in (("ann", 200), ("bob", 200), ("root", 200)):
        r = await client.post("/assets/query", headers=users[name][1], json={"filter": {"set_id": library["priv"]}})
        assert r.status_code == code, name
    r = await client.post("/assets/query", headers=users["bob"][1], json={"filter": {"set_id": library["shared"]}, "sort": "set_order"})
    assert ids_of(r.json()) == [library["c"], library["a"]]
    assert (await client.post("/assets/query", headers=users["bob"][1], json={"sort": "set_order"})).status_code == 422


async def test_my_state_is_personal(client, users, library):
    a = library["a"]
    r = await client.put(f"/assets/{a}/my-state", headers=users["ann"][1], json={"rating": 4, "is_favourite": True})
    assert r.json() == {"rating": 4, "is_favourite": True}
    mine = await query(client, users["ann"][1], filter={"favourite": True, "min_rating": 4})
    assert ids_of(mine) == [a] and mine["items"][0]["rating"] == 4
    assert ids_of(await query(client, users["bob"][1], filter={"favourite": True})) == []
    assert (await client.get(f"/assets/{a}", headers=users["bob"][1])).json()["is_favourite"] is False
    assert (await client.put(f"/assets/{a}/my-state", headers=users["ann"][1], json={"rating": 9, "is_favourite": False})).status_code == 422
    assert (await client.put("/assets/99999999/my-state", headers=users["ann"][1], json={"rating": None, "is_favourite": False})).status_code == 404


async def test_timeline(client, users, library):
    h = users["ann"][1]
    r = await client.post("/assets/timeline", headers=h, json={"group_by": "year"})
    body = r.json()
    assert [(b["period"], b["count"]) for b in body["buckets"]] == [("2015", 1), ("2014", 3)]
    assert body["undated_count"] == 1
    r = await client.post("/assets/timeline", headers=h, json={"group_by": "month", "filter": {"taken_from": "2014-01-01", "taken_to": "2014-12-31"}})
    assert [(b["period"], b["count"]) for b in r.json()["buckets"]] == [("2014-07", 3)]
    assert r.json()["undated_count"] == 0
    r = await client.post("/assets/timeline", headers=h, json={"group_by": "day"})
    assert r.json()["buckets"][0]["period"] == "2015-01-01"
    assert (await client.post("/assets/timeline", headers=h, json={"group_by": "week"})).status_code == 422


async def test_asset_detail(client, users, library):
    L = library
    r = await client.get(f"/assets/{L['a']}", headers=users["bob"][1])
    d = r.json()
    assert r.status_code == 200
    assert d["content_hash"] == L["a_hash"].hex() and d["camera"]["model"] == "Canon X"
    assert d["taken_at"] == "2014-07-19T10:00:00" and d["taken_source"] == "exif"
    assert d["location"]["lat"] == 32.8 and d["location"]["source"] == "exif_gps" and d["location"]["place"] is None
    assert [f["file_name"] for f in d["files"]] == ["a.jpg", "copy_of_a.jpg"]
    assert [t["name"] for t in d["tags"]] == ["beach"]  # the rejected one is hidden
    assert d["set_ids"] == [L["shared"]]  # not the set that does not contain it
    root = users["root"][1]  # hidden originals show only to the admin, with versions=all
    got = (await client.get(f"/assets/{L['orig_a']}", headers=root, params={"versions": "all"})).json()
    assert got["relations"]["derived_ids"] == [L["edit_a"]]
    got = (await client.get(f"/assets/{L['edit_a']}", headers=root, params={"versions": "all"})).json()
    assert got["relations"]["derived_from_id"] == L["orig_a"]
    assert (await client.get("/assets/987654321", headers=users["ann"][1])).status_code == 404
    assert (await client.get("/assets/0", headers=users["ann"][1])).status_code == 422


async def test_folders(client, users, library):
    L, h = library, users["ann"][1]
    sources = (await client.get("/folders", headers=h)).json()["items"]  # the top level: one folder per source
    assert [(f["name"], f["parent_id"], f["relative_path"], f["id"]) for f in sources] == [
        ("Photo library", None, "", L["root"])]
    top = (await client.get("/folders", headers=h, params={"parent_id": L["root"]})).json()["items"]
    assert [f["name"] for f in top] == ["2014", "Misc"]
    assert top[0]["folder_count"] == 1 and top[0]["relative_path"] == "2014"
    jul = (await client.get("/folders", headers=h, params={"parent_id": L["y2014"]})).json()["items"]
    assert [(f["name"], f["asset_count"], f["folder_count"]) for f in jul] == [("07", 3, 0)]  # [Originals] is not counted
    assert (await client.get("/folders", headers=h, params={"parent_id": 99999})).status_code == 404


async def test_duplicates(client, users, library):
    h = users["ann"][1]
    r = await client.get("/duplicates", headers=h)
    body = r.json()
    assert [i["asset"]["id"] for i in body["items"]] == [library["a"]] and len(body["items"][0]["files"]) == 2
    assert body["next_cursor"] is None
    assert (await client.get("/duplicates", headers=h, params={"cursor": "x"})).json()["code"] == "invalid_cursor"


# ---- Image bytes


def jpeg(size=(640, 480)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "blue").save(out, "JPEG")
    return out.getvalue()


@pytest.fixture
async def real_photo(engine, settings, library):
    """Gives asset `a` a real file in the library root."""
    jul = "2014/07"
    target = settings.library_root / jul
    target.mkdir(parents=True, exist_ok=True)
    (target / "a.jpg").write_bytes(jpeg())
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE assets SET byte_size = :s WHERE id = :i"), {"s": len(jpeg()), "i": library["a"]})
    return target / "a.jpg"


async def test_image_variants(client, users, library, real_photo, settings, engine):
    L, h = library, users["ann"][1]
    url = f"/assets/{L['a']}/image"
    r = await client.get(url, headers=h, params={"variant": "thumb"})
    assert (r.status_code, r.json()["code"]) == (404, "preview_not_ready")
    async with engine.connect() as conn:  # the server asked for the previews with a high priority
        job = (await conn.execute(text("SELECT priority FROM jobs WHERE job_type = 'make_previews' AND dedupe_key = :k"), {"k": f"asset:{L['a']}"})).scalar_one()
    assert job >= 100

    from backend.core.previews import render_previews
    render_previews(io.BytesIO(jpeg()), settings.data_dir, L["a_hash"], 10**9, 10**9)
    r = await client.get(url, headers=h, params={"variant": "thumb"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert r.headers["cache-control"] == "private, no-cache"
    etag = r.headers["etag"]
    assert (await client.get(url, headers={**h, "If-None-Match": etag}, params={"variant": "thumb"})).status_code == 304
    r = await client.get(url, headers=h, params={"variant": "preview", "edit_version": 0})
    assert "immutable" in r.headers["cache-control"]

    r = await client.get(url, headers=h, params={"variant": "original"})
    assert r.content == jpeg() and r.headers["content-type"] == "image/jpeg"
    r = await client.get(url, headers=h, params={"variant": "full"})
    assert r.status_code == 200 and Image.open(io.BytesIO(r.content)).size == (640, 480)

    assert (await client.get(url, headers=h, params={"variant": "huge"})).status_code == 422
    assert (await client.get(url, headers=h, params={"variant": "thumb", "edit_version": 3})).status_code == 404
    assert (await client.get(url, params={"variant": "thumb", "token": "x"})).status_code == 401  # never from the URL


async def test_file_missing(client, users, library):
    r = await client.get(f"/assets/{library['gone']}/image", headers=users["ann"][1], params={"variant": "original"})
    assert (r.status_code, r.json()["code"]) == (404, "file_missing")
    r = await client.get(f"/assets/{library['gone']}/image", headers=users["ann"][1], params={"variant": "thumb"})
    assert r.json()["code"] == "file_missing"
