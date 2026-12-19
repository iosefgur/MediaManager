"""queryAssets: start, both directions, prev_cursor; photo_count of people and groups. Synthetic data only."""

import base64
import json
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.api.common import encode_cursor
from backend.api.tests.aihelp import FACE_MODEL, make_asset, make_cluster, make_face, make_folder, make_model, make_person, unit, wipe
from backend.api.tests.test_assets import asset

SORTS = ("taken_desc", "taken_asc", "added_desc", "name_asc")


@pytest.fixture
async def clean(engine):
    await wipe(engine)
    async with engine.connect() as conn:
        before = set((await conn.execute(text("SELECT id FROM assets"))).scalars())
        folders_before = set((await conn.execute(text("SELECT id FROM folders"))).scalars())
        sets_before = set((await conn.execute(text("SELECT id FROM sets"))).scalars())
    yield
    await wipe(engine)
    async with engine.begin() as conn:
        for s in [i for i in (await conn.execute(text("SELECT id FROM sets"))).scalars() if i not in sets_before]:
            await conn.execute(text("DELETE FROM set_items WHERE set_id = :i"), {"i": s})
            await conn.execute(text("DELETE FROM sets WHERE id = :i"), {"i": s})
        new = [i for i in (await conn.execute(text("SELECT id FROM assets"))).scalars() if i not in before]
        await conn.execute(text("DELETE FROM asset_files WHERE asset_id = ANY(CAST(:i AS bigint[]))"), {"i": new})
        await conn.execute(text("DELETE FROM assets WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": new})
        gone = [i for i in (await conn.execute(text("SELECT id FROM folders ORDER BY id DESC"))).scalars() if i not in folders_before]
        for fid in gone:
            await conn.execute(text("DELETE FROM folders WHERE id = :i"), {"i": fid})


pytestmark = pytest.mark.usefixtures("clean")

D = datetime
DATES = [D(2012, 6, 1, 10), D(2012, 6, 1, 10), D(2012, 6, 1, 10), D(2012, 6, 2, 8), D(2013, 1, 1), D(2013, 1, 1),
         D(2014, 5, 5, 5), D(2016, 2, 29, 12), None, None, None]


async def world(engine, name="Nav"):
    f = await make_folder(engine, name)
    got = []
    for i, t in enumerate(DATES):
        got.append(await make_asset(engine, f"n{i}.jpg", folder_id=f, taken=t))
    return f, got


async def q(client, users, folder_id, who="ann", expect=200, **body):
    r = await client.post("/assets/query", headers=users[who][1], json={"filter": {"folder_id": folder_id}, **body})
    assert r.status_code == expect, r.text
    return r.json()


def ids(page):
    return [i["id"] for i in page["items"]]


async def walk(client, users, folder_id, first, sort, limit, **extra):
    """Every photo reached from `first` (a page) going back and forward; checks the pages join up."""
    forward, cur = list(ids(first)), first["next_cursor"]
    while cur:
        page = await q(client, users, folder_id, sort=sort, limit=limit, cursor=cur, **extra)
        assert len(ids(page)) <= limit
        if page["items"]:
            assert page["prev_cursor"]  # came from there
        forward += ids(page)
        cur = page["next_cursor"]
    backward, cur = [], first["prev_cursor"]
    while cur:
        page = await q(client, users, folder_id, sort=sort, limit=limit, cursor=cur, **extra)
        backward = ids(page) + backward
        cur = page["prev_cursor"]
    return backward + forward


async def test_start_asset_every_sort_covers_the_list_once(client, users, engine):
    f, _ = await world(engine)
    for sort in SORTS:
        full = ids(await q(client, users, f, sort=sort, limit=500))
        assert len(full) == len(DATES)
        for limit in (1, 3, 4, 500):
            for i, aid in enumerate(full):
                first = await q(client, users, f, sort=sort, limit=limit, start={"asset_id": aid})
                assert ids(first)[0] == aid and ids(first) == full[i:i + limit]
                assert (first["prev_cursor"] is None) == (i == 0), (sort, i)
                assert (first["next_cursor"] is None) == (i + limit >= len(full))
                assert await walk(client, users, f, first, sort, limit) == full, (sort, limit, i)


async def test_plain_query_has_no_prev_and_old_cursor_reads_forwards(client, users, engine):
    f, _ = await world(engine)
    page = await q(client, users, f, limit=3)
    assert page["prev_cursor"] is None and page["next_cursor"]
    raw = base64.urlsafe_b64decode(page["next_cursor"] + "=" * (-len(page["next_cursor"]) % 4))
    assert "d" not in json.loads(raw)  # the cursor of a forward page is the old form
    nxt = await q(client, users, f, limit=3, cursor=page["next_cursor"])
    assert ids(nxt) == ids(await q(client, users, f, limit=6))[3:6]
    assert nxt["prev_cursor"]


async def test_start_at_end_and_undated(client, users, engine):
    f, _ = await world(engine)
    for sort in ("taken_desc", "taken_asc", "added_desc", "name_asc"):
        full = ids(await q(client, users, f, sort=sort, limit=500))
        end = await q(client, users, f, sort=sort, limit=4, start={"at": "end"})
        assert ids(end) == full[-4:] and end["next_cursor"] is None and end["prev_cursor"]
        assert await walk(client, users, f, end, sort, 4) == full
        whole = await q(client, users, f, sort=sort, limit=500, start={"at": "end"})
        assert ids(whole) == full and whole["prev_cursor"] is None
    for sort in ("taken_desc", "taken_asc"):
        full = ids(await q(client, users, f, sort=sort, limit=500))
        und = await q(client, users, f, sort=sort, limit=2, start={"at": "undated"})
        assert ids(und) == full[-3:-1] and und["prev_cursor"] and und["next_cursor"]
        assert await walk(client, users, f, und, sort, 2) == full
        und = await q(client, users, f, sort=sort, limit=5, start={"at": "undated"})
        assert ids(und) == full[-3:]
        assert (await q(client, users, f, sort="name_asc", expect=422, start={"at": "undated"}))["code"] == "validation_failed"


async def test_start_period(client, users, engine):
    f, a = await world(engine)
    desc = ids(await q(client, users, f, sort="taken_desc", limit=500))
    asc = ids(await q(client, users, f, sort="taken_asc", limit=500))
    day_ids = a[:3]
    # a year, a month, a day with photos
    for sort, full in (("taken_desc", desc), ("taken_asc", asc)):
        for period, members in (("2012", a[:4]), ("2012-06", a[:4]), ("2012-06-01", a[:3]), ("2013-01-01", a[4:6]), ("2016", [a[7]])):
            page = await q(client, users, f, sort=sort, limit=500, start={"period": period})
            first = ids(page)[0]
            assert first in members, (sort, period)
            assert ids(page) == full[full.index(first):]
            # the first photo is the newest (desc) or the oldest (asc) of the period
            assert first == [i for i in full if i in members][0]
            mid = await q(client, users, f, sort=sort, limit=2, start={"period": period})
            assert await walk(client, users, f, mid, sort, 2) == full
    # a period without photos: desc begins at the next older one, asc at the next newer one
    page = await q(client, users, f, sort="taken_desc", limit=500, start={"period": "2015"})
    assert ids(page)[0] == a[6]
    page = await q(client, users, f, sort="taken_asc", limit=500, start={"period": "2015"})
    assert ids(page)[0] == a[7]
    page = await q(client, users, f, sort="taken_desc", limit=500, start={"period": "2012-06-03"})
    assert ids(page)[0] == a[3] and page["prev_cursor"]
    # nothing older than the period: the undated follow
    page = await q(client, users, f, sort="taken_desc", limit=500, start={"period": "1999"})
    assert ids(page) == desc[-3:]
    page = await q(client, users, f, sort="taken_asc", limit=500, start={"period": "2030"})
    assert ids(page) == asc[-3:]
    # newest first, a period after everything starts at the top
    page = await q(client, users, f, sort="taken_desc", limit=500, start={"period": "2030"})
    assert ids(page) == desc and page["prev_cursor"] is None


async def test_period_beyond_the_end_gives_the_last_page(client, users, engine):
    f = await make_folder(engine, "NavDated")
    a = [await make_asset(engine, f"x{i}.jpg", folder_id=f, taken=t) for i, t in enumerate(DATES[:8])]
    asc = ids(await q(client, users, f, sort="taken_asc", limit=500))
    page = await q(client, users, f, sort="taken_asc", limit=3, start={"period": "2030"})
    assert ids(page) == asc[-3:] and page["next_cursor"] is None and page["prev_cursor"]
    page = await q(client, users, f, sort="taken_desc", limit=3, start={"period": "1990"})
    assert ids(page) == ids(await q(client, users, f, sort="taken_desc", limit=500))[-3:]
    assert len(a) == 8


async def test_set_order(client, users, engine):
    f, a = await world(engine, "NavSet")
    uid = users["ann"][0]
    async with engine.begin() as conn:
        s = (await conn.execute(text("INSERT INTO sets (owner_id, name) VALUES (:o, 'navset') RETURNING id"), {"o": uid})).scalar_one()
        order = [a[5], a[0], a[9], a[3], a[8]]
        for pos, aid in enumerate(order, 1):
            await conn.execute(text("INSERT INTO set_items (set_id, asset_id, position, added_by) VALUES (:s, :a, :p, :u)"),
                               {"s": s, "a": aid, "p": pos * 10, "u": uid})

    async def sq(**body):
        r = await client.post("/assets/query", headers=users["ann"][1], json={"filter": {"set_id": s}, "sort": "set_order", **body})
        assert r.status_code == 200, r.text
        return r.json()

    assert ids(await sq(limit=500)) == order
    for limit in (1, 2, 5):
        for i, aid in enumerate(order):
            first = await sq(limit=limit, start={"asset_id": aid})
            assert ids(first) == order[i:i + limit]
            got = ids(first)
            cur = first["next_cursor"]
            while cur:
                pg = await sq(limit=limit, cursor=cur)
                got += ids(pg)
                cur = pg["next_cursor"]
            cur, back = first["prev_cursor"], []
            while cur:
                pg = await sq(limit=limit, cursor=cur)
                back = ids(pg) + back
                cur = pg["prev_cursor"]
            assert back + got == order
    end = await sq(limit=2, start={"at": "end"})
    assert ids(end) == order[-2:] and end["next_cursor"] is None
    r = await client.post("/assets/query", headers=users["ann"][1],
                          json={"filter": {"set_id": s}, "sort": "set_order", "start": {"asset_id": a[1]}})
    assert r.status_code == 404 and r.json()["code"] == "asset_not_in_list"


async def test_not_in_list_and_422(client, users, engine):
    f, a = await world(engine, "NavErr")
    hidden = await make_asset(engine, "h.jpg", folder_id=f, in_originals=True)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE asset_files SET status = 'missing', missing_since = now() WHERE asset_id = :a"), {"a": a[2]})
    for aid in (hidden, a[2], 99999999):
        r = await client.post("/assets/query", headers=users["ann"][1], json={"filter": {"folder_id": f}, "start": {"asset_id": aid}})
        assert (r.status_code, r.json()["code"]) == (404, "asset_not_in_list"), aid
    other = await make_folder(engine, "NavOther")
    r = await client.post("/assets/query", headers=users["ann"][1], json={"filter": {"folder_id": other}, "start": {"asset_id": a[0]}})
    assert r.json()["code"] == "asset_not_in_list"
    r = await client.post("/assets/query", headers=users["ann"][1], json={"filter": {"set_id": 99999999}, "start": {"asset_id": a[0]}})
    assert (r.status_code, r.json()["code"]) == (404, "not_found")
    page = await q(client, users, f, limit=2)
    for body in (
        {"start": {"at": "end"}, "cursor": page["next_cursor"]},
        {"start": {}}, {"start": {"at": "end", "period": "2012"}}, {"start": {"at": "middle"}},
        {"start": {"period": "2012-02-30"}}, {"start": {"period": "2012-13"}}, {"start": {"period": "12"}},
        {"start": {"asset_id": 0}}, {"start": {"x": 1}},
    ):
        r = await client.post("/assets/query", headers=users["ann"][1], json={"filter": {"folder_id": f}, **body})
        assert (r.status_code, r.json()["code"]) == (422, "validation_failed"), body
    r = await client.post("/assets/query", headers=users["ann"][1],
                          json={"filter": {"folder_id": f}, "sort": "added_desc", "start": {"period": "2012"}})
    assert r.json()["code"] == "validation_failed"
    # a cursor of other parameters stays invalid; limit may change
    bad = await client.post("/assets/query", headers=users["ann"][1],
                            json={"filter": {"folder_id": f}, "sort": "taken_asc", "cursor": page["next_cursor"]})
    assert bad.json()["code"] == "invalid_cursor"
    ok = await q(client, users, f, limit=5, cursor=page["next_cursor"])
    assert len(ids(ok)) == 5


async def test_empty_list(client, users, engine):
    empty = await make_folder(engine, "NavEmpty")
    for start in ({"at": "end"}, {"at": "undated"}, {"period": "2012"}):
        page = await q(client, users, empty, start=start)
        assert page == {"items": [], "next_cursor": None, "prev_cursor": None}
    r = await client.post("/assets/query", headers=users["ann"][1], json={"filter": {"folder_id": empty}, "start": {"asset_id": 5}})
    assert r.json()["code"] == "asset_not_in_list"


async def test_similar_has_prev_cursor(client, users, engine):
    a = await make_asset(engine, "s.jpg")
    r = await client.get(f"/assets/{a}/similar", headers=users["ann"][1])
    assert r.status_code == 200 and r.json() == {"items": [], "next_cursor": None, "prev_cursor": None}


# ---------------------------------------------------------------- photo_count


async def timeline_total(client, users, flt):
    r = await client.post("/assets/timeline", headers=users["ann"][1], json={"filter": flt, "group_by": "day"})
    assert r.status_code == 200, r.text
    return sum(b["count"] for b in r.json()["buckets"]) + r.json()["undated_count"]


async def listed(client, users, flt):
    r = await client.post("/assets/query", headers=users["ann"][1], json={"filter": flt, "limit": 500})
    assert r.status_code == 200, r.text
    return len(ids(r.json()))


async def test_photo_count_of_people_and_groups(client, users, engine):
    ann = users["ann"][0]
    fm = await make_model(engine, "face", FACE_MODEL)
    cluster = await make_cluster(engine, fm)
    other = await make_cluster(engine, fm)
    a = [await make_asset(engine, f"p{i}.jpg") for i in range(6)]
    hidden = await make_asset(engine, "h.jpg", in_originals=True)
    gone = await make_asset(engine, "g.jpg")
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE asset_files SET status = 'missing', missing_since = now() WHERE asset_id = :a"), {"a": gone})
    pid = await make_person(engine, "Pat", ann)
    merged = await make_person(engine, "Pat2", ann)
    solo = await make_person(engine, "Solo", ann)
    n = iter(range(100))

    async def face(asset_id, **kw):
        return await make_face(engine, asset_id, fm, unit(512, (next(n), 1.0)), **kw)

    conf = {"person": pid, "status": "confirmed", "user_id": ann}
    await face(a[0], cluster=cluster, **conf)
    await face(a[0], cluster=cluster, **conf)  # two faces of one person in one photo
    await face(a[1], cluster=cluster, **conf)
    await face(hidden, cluster=cluster, **conf)  # hidden original
    await face(gone, cluster=cluster, **conf)  # file missing
    await face(a[2], cluster=cluster, person=pid, status="suggested", match=0.5)  # not confirmed
    await face(a[3], cluster=cluster)  # a group face of nobody yet
    await face(a[3], cluster=cluster)  # a second face in the same photo
    await face(gone, cluster=cluster, person=pid, status="suggested", match=0.4)  # file missing
    await face(hidden, cluster=cluster)  # hidden original
    await face(a[3], cluster=other)
    await face(a[4], cluster=other)
    await face(a[4], cluster=other, person=solo, status="confirmed", user_id=ann)
    await face(a[5], person=merged, status="confirmed", user_id=ann)
    await face(a[1], person=merged, status="confirmed", user_id=ann)  # a[1] again, through the merge
    await face(a[0], person=solo, status="confirmed", user_id=ann)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE persons SET merged_into_id = :t WHERE id = :s"), {"t": pid, "s": merged})

    people = {p["id"]: p for p in (await client.get("/people", headers=users["ann"][1])).json()["items"]}
    assert merged not in people
    assert people[pid]["photo_count"] == 3  # a0, a1, a5
    assert people[solo]["photo_count"] == 2 and people[pid]["confirmed_count"] == 3  # faces and photos differ; the missing file's face is not counted
    for p in people.values():
        flt = {"person_ids": [p["id"]]}
        assert p["photo_count"] == await timeline_total(client, users, flt) == await listed(client, users, flt), p["name"]
    one = (await client.get(f"/people/{pid}", headers=users["ann"][1])).json()
    assert one["photo_count"] == 3

    groups = {g["id"]: g for g in (await client.get("/face-clusters", headers=users["ann"][1])).json()["items"]}
    assert set(groups) == {cluster, other}
    assert groups[cluster]["face_count"] > groups[cluster]["photo_count"]
    assert groups[cluster]["photo_count"] == 2  # a2 and a3; not the missing or the hidden one
    assert groups[cluster]["face_count"] == 3  # a2, a3, a3; the missing file's face is not counted
    for g in groups.values():
        flt = {"face_cluster_id": g["id"]}
        assert g["photo_count"] == await timeline_total(client, users, flt) == await listed(client, users, flt)
