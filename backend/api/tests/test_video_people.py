"""People in videos: `bulkSetVideoPeople`, its undo and events, `AssetDetail.video_people`,
`AssetSummary.probable_person_ids`, People counts, `deletePerson`, merging, and the place a video
borrows (docs/architecture.md, "People in videos"). The library is video_people_world.py, rebuilt for
each test because most of them decide something."""

from __future__ import annotations

import asyncio
import json

import asyncpg
import pytest
from sqlalchemy import text

from backend.api.tests import video_people_world as vpw
from backend.core.db import asyncpg_dsn


@pytest.fixture
async def w(engine, users):
    world = await vpw.build(engine, users)
    yield world
    await vpw.reset(engine)


def H(users, name="ann"):
    return users[name][1]


async def decide(client, users, action, assets, persons, user="ann", expect=200):
    r = await client.post("/assets/bulk-video-people", headers=H(users, user),
                          json={"asset_ids": assets, "person_ids": persons, "action": action})
    assert r.status_code == expect, r.text
    return r.json()


async def detail(client, users, asset_id):
    r = await client.get(f"/assets/{asset_id}", headers=H(users))
    assert r.status_code == 200, r.text
    return r.json()


async def rows(engine, sql, **p):
    async with engine.connect() as conn:
        return [tuple(r) for r in await conn.execute(text(sql), p)]


async def vp_rows(engine, w, key):
    return sorted(await rows(
        engine, "SELECT person_id, status, source, photo_count, decided_by IS NOT NULL FROM video_people"
        " WHERE asset_id = :a", a=w.ids[key]))


async def test_the_rule_made_the_guesses(engine, w):
    o, b = w.persons[vpw.ORLA], w.persons[vpw.BRAM]
    assert await vp_rows(engine, w, "hv1") == sorted([(o, "probable", "same_folder_photos", 2, False),
                                                      (b, "probable", "same_folder_photos", 1, False)])
    assert await vp_rows(engine, w, "hv3") == sorted([(o, "probable", "same_folder_photos", 1, False),
                                                      (b, "probable", "same_folder_photos", 1, False)])
    assert await vp_rows(engine, w, "lv1") == [(o, "probable", "same_folder_photos", 1, False)]
    for key in ("hv2", "hv4", "qv1"):
        assert await vp_rows(engine, w, key) == []
    # evidence: closest in time first (hv1 at 14:20: h2 14:10 before h1 14:00)
    ev = await rows(engine, "SELECT evidence_asset_ids FROM video_people WHERE asset_id = :a AND person_id = :p",
                    a=w.ids["hv1"], p=o)
    assert ev == [([w.ids["h2"], w.ids["h1"]],)]


async def test_summary_and_detail(client, users, w):
    o, b = w.persons[vpw.ORLA], w.persons[vpw.BRAM]
    d = await detail(client, users, w.ids["hv1"])
    assert d["probable_person_ids"] == sorted([o, b])
    assert [(p["person_name"], p["status"], p["source"], p["photo_count"], p["decided_by"], p["decided_at"])
            for p in d["video_people"]] == [(vpw.BRAM, "probable", "same_folder_photos", 1, None, None),
                                            (vpw.ORLA, "probable", "same_folder_photos", 2, None, None)]
    assert d["video_people"][1]["evidence_asset_ids"] == [w.ids["h2"], w.ids["h1"]]
    for key in ("h1", "h3"):  # a photo has none of it (h3 is hidden for a member: 404)
        if key == "h1":
            p = await detail(client, users, w.ids[key])
            assert p["probable_person_ids"] == [] and p["video_people"] == [] and len(p["faces"]) == 1
    assert (await detail(client, users, w.ids["hv2"]))["video_people"] == []
    listed = (await client.post("/assets/query", headers=H(users), json={"filter": {"media_kind": "video"}})).json()
    assert {i["id"]: i["probable_person_ids"] for i in listed["items"]}[w.ids["hv3"]] == sorted([o, b])
    assert {i["id"]: i["probable_person_ids"] for i in listed["items"]}[w.ids["qv1"]] == []


async def test_confirm_remove_skip_and_the_detail(client, users, engine, w):
    o, b, c = (w.persons[n] for n in (vpw.ORLA, vpw.BRAM, vpw.CASS))
    hv1, hv3 = w.ids["hv1"], w.ids["hv3"]
    r = await decide(client, users, "confirm", [hv1], [o])
    assert (r["matched"], r["changed"], r["skipped"]) == (1, 1, 0) and r["change_id"]
    r = await decide(client, users, "confirm", [hv1], [o])  # already confirmed: skipped, nothing to undo
    assert r == {"matched": 1, "changed": 0, "skipped": 1, "change_id": None}
    r = await decide(client, users, "confirm", [hv1], [c], user="bob")  # added by hand, by another member
    assert r["changed"] == 1
    r = await decide(client, users, "remove", [hv1, hv3], [b])
    assert (r["matched"], r["changed"], r["skipped"]) == (2, 2, 0)
    r = await decide(client, users, "remove", [hv1, hv3], [b])
    assert (r["changed"], r["skipped"], r["change_id"]) == (0, 2, None)
    await vpw.run_rule(engine)  # the rule leaves decisions alone, and does not suggest Bram again
    d = await detail(client, users, hv1)
    assert [(p["person_name"], p["status"], p["source"]) for p in d["video_people"]] == [
        (vpw.CASS, "confirmed", "human"), (vpw.ORLA, "confirmed", "same_folder_photos")]
    assert d["probable_person_ids"] == []
    assert d["video_people"][0]["decided_by"] == users["bob"][0] and d["video_people"][0]["decided_at"]
    assert d["video_people"][1]["decided_by"] == users["ann"][0] and d["video_people"][1]["photo_count"] == 2
    assert [p["person_name"] for p in (await detail(client, users, hv3))["video_people"]] == [vpw.ORLA]
    # a removal is kept as a row, and counts nowhere
    assert (b, "removed") in {(p, s) for p, s, *_ in await vp_rows(engine, w, "hv1")}
    bram = (await client.get(f"/people/{b}", headers=H(users))).json()
    assert (bram["photo_count"], bram["video_count"], bram["probable_video_count"]) == (1, 0, 0)
    # the latest decision wins, whoever made it
    r = await decide(client, users, "confirm", [hv1], [b], user="root")
    assert r["changed"] == 1
    assert {p["person_name"]: p["status"] for p in (await detail(client, users, hv1))["video_people"]}[vpw.BRAM] == "confirmed"


async def test_every_member_may_decide_and_an_admin_too(client, users, w):
    for name in ("root", "ann", "bob"):
        r = await decide(client, users, "confirm", [w.ids["qv1"]], [w.persons[vpw.CASS]], user=name)
        assert r["changed"] == (1 if name == "root" else 0)


async def test_errors_change_nothing(client, users, engine, w):
    o, b = w.persons[vpw.ORLA], w.persons[vpw.BRAM]
    before = await rows(engine, "SELECT asset_id, person_id, status FROM video_people ORDER BY 1, 2")
    changes = await rows(engine, "SELECT count(*) FROM changes WHERE kind = 'video_people'")
    r = await decide(client, users, "remove", [w.ids["hv1"], 999_999, w.ids["hv3"]], [o], expect=404)
    assert r["code"] == "not_found" and r["details"] == {"asset_ids": [999_999]}
    r = await decide(client, users, "remove", [w.ids["hv1"]], [o, 999_999, 888_888], expect=404)
    assert r["details"] == {"person_ids": [888_888, 999_999]}
    r = await decide(client, users, "confirm", [w.ids["hv1"], w.ids["h1"], w.ids["l1"]], [o], expect=409)
    assert r["code"] == "not_a_video" and r["details"] == {"asset_ids": sorted([w.ids["h1"], w.ids["l1"]])}
    r = await decide(client, users, "confirm", [w.ids["h3"]], [o], expect=404)  # hidden: [Originals]
    assert r["details"] == {"asset_ids": [w.ids["h3"]]}
    for body in ({"asset_ids": [], "person_ids": [o], "action": "confirm"},
                 {"asset_ids": [w.ids["hv1"]], "person_ids": [], "action": "confirm"},
                 {"asset_ids": [w.ids["hv1"]], "person_ids": [o], "action": "maybe"},
                 {"asset_ids": [w.ids["hv1"]], "person_ids": list(range(1, 22)), "action": "confirm"},
                 {"asset_ids": list(range(1, 1002)), "person_ids": [o], "action": "confirm"},
                 {"asset_ids": [w.ids["hv1"]], "person_ids": [o], "action": "confirm", "extra": 1}):
        assert (await client.post("/assets/bulk-video-people", headers=H(users), json=body)).status_code == 422, body
    assert (await client.post("/assets/bulk-video-people", json={})).status_code == 401
    assert await rows(engine, "SELECT asset_id, person_id, status FROM video_people ORDER BY 1, 2") == before
    assert await rows(engine, "SELECT count(*) FROM changes WHERE kind = 'video_people'") == changes
    del b


async def test_a_merged_person_is_refused_with_the_survivor(client, users, engine, w):
    o, b, c = (w.persons[n] for n in (vpw.ORLA, vpw.BRAM, vpw.CASS))
    async with engine.connect() as conn:
        rb = (await conn.execute(text("SELECT revision FROM persons WHERE id = :i"), {"i": b})).scalar_one()
        rc = (await conn.execute(text("SELECT revision FROM persons WHERE id = :i"), {"i": c})).scalar_one()
    m = await client.post(f"/people/{b}/merge", headers=H(users, "root"),
                          json={"revision": rb, "into_person_id": c, "into_revision": rc})
    assert m.status_code == 200, m.text
    r = await decide(client, users, "confirm", [w.ids["hv1"]], [o, b], expect=409)
    assert r["code"] == "person_merged" and r["details"] == {"person_id": b, "merged_into_id": c}
    # the rows of Bram moved to Cass (probable in hv1 and hv3)
    assert await rows(engine, "SELECT asset_id, status FROM video_people WHERE person_id = :p ORDER BY 1", p=c) == sorted(
        [(w.ids["hv1"], "probable"), (w.ids["hv3"], "probable")])
    assert await rows(engine, "SELECT count(*) FROM video_people WHERE person_id = :p", p=b) == [(0,)]
    cass = (await client.get(f"/people/{b}", headers=H(users))).json()  # a merged ID answers with the survivor
    assert (cass["id"], cass["video_count"], cass["probable_video_count"]) == (c, 2, 2)


async def test_merging_keeps_the_stronger_decision(client, users, engine, w):
    o, b, c = (w.persons[n] for n in (vpw.ORLA, vpw.BRAM, vpw.CASS))
    await decide(client, users, "confirm", [w.ids["hv1"]], [c])  # Cass confirmed by hand in hv1
    await decide(client, users, "remove", [w.ids["hv3"]], [c])  # Cass removed from hv3 (a "removed" without a guess)
    async with engine.connect() as conn:
        rb = (await conn.execute(text("SELECT revision FROM persons WHERE id = :i"), {"i": b})).scalar_one()
        rc = (await conn.execute(text("SELECT revision FROM persons WHERE id = :i"), {"i": c})).scalar_one()
    assert (await client.post(f"/people/{b}/merge", headers=H(users, "root"),
                              json={"revision": rb, "into_person_id": c, "into_revision": rc})).status_code == 200
    got = dict(await rows(engine, "SELECT asset_id, status FROM video_people WHERE person_id = :p ORDER BY 1", p=c))
    assert got == {w.ids["hv1"]: "confirmed", w.ids["hv3"]: "removed"}  # confirmed beats a guess, removed beats a guess
    p = (await client.get(f"/people/{c}", headers=H(users))).json()
    assert (p["video_count"], p["probable_video_count"]) == (1, 0)


async def test_undo(client, users, engine, w):
    o, c = w.persons[vpw.ORLA], w.persons[vpw.CASS]
    before = await vp_rows(engine, w, "hv1")
    r = await decide(client, users, "confirm", [w.ids["hv1"]], [o, c])
    assert r["changed"] == 2
    assert (await client.post(f"/changes/{r['change_id']}/undo", headers=H(users, "bob"))).status_code == 403
    u = await client.post(f"/changes/{r['change_id']}/undo", headers=H(users))
    assert u.status_code == 200 and (u.json()["matched"], u.json()["changed"], u.json()["skipped"]) == (2, 2, 0), u.text
    assert await vp_rows(engine, w, "hv1") == before  # the guess is a guess again; Cass is gone
    assert (f"asset:{w.ids['hv1']}",) in await rows(
        engine, "SELECT dedupe_key FROM jobs WHERE job_type = 'borrow_from_photos' AND status = 'queued'")
    again = await client.post(f"/changes/{r['change_id']}/undo", headers=H(users))
    assert again.json() == {"matched": 0, "changed": 0, "skipped": 0, "change_id": None}
    # a removal, undone by the admin
    r = await decide(client, users, "remove", [w.ids["hv1"]], [o])
    assert (await client.post(f"/changes/{r['change_id']}/undo", headers=H(users, "root"))).json()["changed"] == 1
    assert await vp_rows(engine, w, "hv1") == before
    # rows changed since are kept: confirm, then remove, then undo the first
    first = await decide(client, users, "confirm", [w.ids["hv1"]], [o])
    await decide(client, users, "remove", [w.ids["hv1"]], [o])
    u = await client.post(f"/changes/{first['change_id']}/undo", headers=H(users))
    assert (u.json()["matched"], u.json()["changed"], u.json()["skipped"]) == (1, 0, 1)
    assert (o, "removed") in {(p, s) for p, s, *_ in await vp_rows(engine, w, "hv1")}


async def test_deleting_a_person(client, users, engine, w):
    b = w.persons[vpw.BRAM]

    async def revision(i):
        return (await client.get(f"/people/{i}", headers=H(users))).json()["revision"]

    async with engine.begin() as conn:  # a person without faces, so only the videos can hold them
        dara = (await conn.execute(text("INSERT INTO persons (name, created_by) VALUES ('Dara Quill', :u) RETURNING id"),
                                   {"u": users["ann"][0]})).scalar_one()
    await decide(client, users, "confirm", [w.ids["qv1"]], [dara])
    d = await client.delete(f"/people/{dara}", headers=H(users), params={"revision": await revision(dara)})
    assert (d.status_code, d.json()["code"]) == (409, "person_in_use")  # confirmed in a video
    await decide(client, users, "remove", [w.ids["hv2"], w.ids["qv1"]], [dara])  # now only removals
    d = await client.delete(f"/people/{dara}", headers=H(users), params={"revision": await revision(dara)})
    assert d.status_code == 204, d.text
    assert await rows(engine, "SELECT count(*) FROM video_people WHERE person_id = :p", p=dara) == [(0,)]
    # Bram: faces confirmed, so in use anyway
    d = await client.delete(f"/people/{b}", headers=H(users), params={"revision": await revision(b)})
    assert d.json()["code"] == "person_in_use"


async def test_deleting_a_person_with_only_guesses_tells_the_videos(client, users, engine, settings, w):
    # A person whose only trace is a guess: take the face away, the rule finds nothing, and the
    # guess is gone with the rule. Make the guess first, then drop the face by hand (setup, not API).
    o = w.persons[vpw.ORLA]
    async with engine.begin() as conn:
        pid = (await conn.execute(text("INSERT INTO persons (name, created_by) VALUES ('Dara Quill', :u) RETURNING id"),
                                  {"u": users["ann"][0]})).scalar_one()
        await conn.execute(text("SET LOCAL session_replication_role = replica"))
        await conn.execute(text("INSERT INTO video_people (asset_id, person_id, source, status, photo_count)"
                                " VALUES (:a, :p, 'same_folder_photos', 'probable', 1)"), {"a": w.ids["hv1"], "p": pid})
    listener = await asyncpg.connect(asyncpg_dsn(settings.database_url))
    got = []
    await listener.add_listener("mm_events", lambda *a: got.append(json.loads(a[3])))
    try:
        rev = (await client.get(f"/people/{pid}", headers=H(users))).json()["revision"]
        assert (await client.delete(f"/people/{pid}", headers=H(users), params={"revision": rev})).status_code == 204
        await asyncio.sleep(0.3)
    finally:
        await listener.close()
    assert await rows(engine, "SELECT count(*) FROM video_people WHERE person_id = :p", p=pid) == [(0,)]
    types = [(e["type"], e["data"]) for e in got]
    assert ("asset.changed", {"asset_ids": [w.ids["hv1"]], "aspects": ["people"]}) in types
    assert any(t == "person.changed" and d["person_id"] == pid and d["deleted"] for t, d in types)
    del o


async def test_events_of_a_decision_and_its_undo(client, users, settings, w):
    o, b = w.persons[vpw.ORLA], w.persons[vpw.BRAM]
    listener = await asyncpg.connect(asyncpg_dsn(settings.database_url))
    got = []
    await listener.add_listener("mm_events", lambda *a: got.append(json.loads(a[3])))
    try:
        r = await decide(client, users, "remove", [w.ids["hv1"], w.ids["hv3"]], [o, b])
        await asyncio.sleep(0.3)
        mine = [(e["type"], e["data"]) for e in got]
        assert ("asset.changed", {"asset_ids": sorted([w.ids["hv1"], w.ids["hv3"]]), "aspects": ["people"]}) in mine
        assert sorted(d["person_id"] for t, d in mine if t == "person.changed") == sorted([o, b])
        got.clear()
        await decide(client, users, "remove", [w.ids["hv1"]], [o])  # nothing changed: nothing sent
        await asyncio.sleep(0.2)
        assert got == []
        await client.post(f"/changes/{r['change_id']}/undo", headers=H(users))
        await asyncio.sleep(0.3)
        again = [(e["type"], e["data"]) for e in got]
        assert ("asset.changed", {"asset_ids": sorted([w.ids["hv1"], w.ids["hv3"]]), "aspects": ["people"]}) in again
        assert sorted(d["person_id"] for t, d in again if t == "person.changed") == sorted([o, b])
    finally:
        await listener.close()


async def test_names_find_a_confirmed_person_of_a_video_only(client, users, w):
    c = w.persons[vpw.CASS]
    s = await client.post("/search", headers=H(users), json={"query": "cass"})
    assert s.json()["items"] == [] and [p["text"] for p in s.json()["people"]] == ["cass"]  # she has a face (hidden photo)
    await decide(client, users, "confirm", [w.ids["qv1"]], [c])
    s = await client.post("/search", headers=H(users), json={"query": "cass", "filter": {"media_kind": "image"}})
    assert s.json()["items"] == []
    s = await client.post("/search", headers=H(users), json={"query": "cass"})
    assert [i["asset"]["id"] for i in s.json()["items"]] == [w.ids["qv1"]] and s.json()["total"] == 1


async def test_a_person_with_a_video_only_is_a_name(client, users, engine, w):
    """No face at all, only a row of video_people: still recognised in a search (docs: "Counting at once")."""
    async with engine.begin() as conn:
        pid = (await conn.execute(text("INSERT INTO persons (name, created_by) VALUES ('Dara Quill', :u) RETURNING id"),
                                  {"u": users["ann"][0]})).scalar_one()
    s = await client.post("/search", headers=H(users), json={"query": "dara"})
    assert s.json()["people"] == [] and s.json()["items"] == []  # nothing yet: not a name
    await decide(client, users, "confirm", [w.ids["hv2"]], [pid])
    s = await client.post("/search", headers=H(users), json={"query": "dara"})
    assert [p["text"] for p in s.json()["people"]] == ["dara"]
    assert [i["asset"]["id"] for i in s.json()["items"]] == [w.ids["hv2"]]
    assert s.json()["items"][0]["matched"] == ["person"]


# ---- the place a video borrows, and the bulk place

async def loc(client, users, key, w):
    return (await detail(client, users, w.ids[key]))["location"]


async def location_rows(engine, w, key):
    return sorted(await rows(engine, "SELECT source, status, decided_by IS NOT NULL FROM asset_locations"
                                     " WHERE asset_id = :a", a=w.ids[key]))


async def bulk_place(client, users, ids, location, **kw):
    r = await client.post("/assets/bulk-location", headers=H(users),
                          json={"selection": {"asset_ids": ids}, "location": location, **kw})
    assert r.status_code == 200, r.text
    return r.json()


async def test_a_bulk_place_wins_over_the_borrowed_one_and_the_undo_gives_it_back(client, users, engine, w):
    hv1 = w.ids["hv1"]
    assert (await loc(client, users, "hv1", w))["source"] == "same_folder_photos"
    r = await bulk_place(client, users, [hv1], {"type": "point", "lat": 10.5, "lon": 20.5})
    assert (r["matched"], r["changed"], r["skipped"]) == (1, 1, 0)  # not skipped: it is no GPS
    assert await location_rows(engine, w, "hv1") == [("human", "confirmed", True), ("same_folder_photos", "auto", False)]
    got = await loc(client, users, "hv1", w)
    assert (got["source"], got["lat"], got["is_approximate"]) == ("human", 10.5, False)
    await vpw.run_rule(engine)  # the rule leaves it alone
    assert (await loc(client, users, "hv1", w))["source"] == "human"
    u = await client.post(f"/changes/{r['change_id']}/undo", headers=H(users))
    assert u.status_code == 200
    assert (await loc(client, users, "hv1", w))["source"] == "same_folder_photos"


async def test_unknown_rejects_the_borrowed_place_and_the_undo_uses_it_again(client, users, engine, w):
    hv1, h1 = w.ids["hv1"], w.ids["h1"]
    dry = await bulk_place(client, users, [hv1, h1, w.ids["hv2"]], {"type": "unknown"}, dry_run=True)
    assert (dry["matched"], dry["changed"], dry["skipped"]) == (3, 2, 1)  # hv1 (borrowed), h1 (GPS); hv2 has none
    assert (await loc(client, users, "hv1", w))["source"] == "same_folder_photos"  # a dry run changes nothing
    r = await bulk_place(client, users, [hv1, h1, w.ids["hv2"]], {"type": "unknown"})
    assert (r["changed"], r["skipped"]) == (2, 1)
    assert await location_rows(engine, w, "hv1") == [("same_folder_photos", "rejected", True)]
    assert await loc(client, users, "hv1", w) is None
    await vpw.run_rule(engine)  # a rejected claim is never touched or made again
    assert await location_rows(engine, w, "hv1") == [("same_folder_photos", "rejected", True)]
    assert await loc(client, users, "hv1", w) is None
    u = await client.post(f"/changes/{r['change_id']}/undo", headers=H(users))
    assert u.status_code == 200
    assert await location_rows(engine, w, "hv1") == [("same_folder_photos", "auto", False)]
    assert (await loc(client, users, "hv1", w))["source"] == "same_folder_photos"
    assert (await loc(client, users, "h1", w))["source"] == "exif_gps"


async def test_a_person_confirmed_place_is_not_unknown_able(client, users, engine, w):
    hv1 = w.ids["hv1"]
    await bulk_place(client, users, [hv1], {"type": "point", "lat": 10.5, "lon": 20.5})
    r = await bulk_place(client, users, [hv1], {"type": "unknown"})
    assert (r["changed"], r["skipped"]) == (0, 1)  # a person's entry is changed by hand
