"""Search scenarios of "Faces in videos" (agents.md, section 8; docs/architecture.md, "Faces in
videos", "Search scenarios"): exact counts and exact files, in an invented library of their own
(video_faces_world.py) so that no existing scenario finds its files. No expected result of
test_search_scenarios.py, test_video_scenarios.py or test_video_people_scenarios.py is changed.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from backend.api.tests import test_search_scenarios as ts
from backend.api.tests import video_faces_world as vfw
from backend.api.tests.test_search_scenarios import N
from backend.api.tests.video_people_world import run_rule

pytestmark = pytest.mark.usefixtures("flib")


@pytest.fixture(scope="module")
async def flib(engine, users):
    world = await vfw.build(engine, users)
    yield world
    await vfw.reset(engine)


SCENARIOS = [
    # a person found only through a confirmed video face; the hidden video's face finds nothing
    N("names ulf: only a video", "ulf", "kv2", people=("ulf",)),
    N("names ulf, media_kind image", "ulf", "", people=("ulf",), req={"filter": {"media_kind": "image"}}),
    N("names ulf, media_kind video", "ulf", "kv2", people=("ulf",), req={"filter": {"media_kind": "video"}}),
    N("names ulf in the other folder", "ulf", "", people=("ulf",), req={"filter": {"folder_id": "@folder:Pier Notes"}}),
    # Tove: the photo; the video she is probably in is a guess and does not count, nor does the suggested face
    N("names tove: the photo, not the guess", "tove", "k1", people=("tove",), ordered=True),
    N("names tove, media_kind image", "tove", "k1", people=("tove",), req={"filter": {"media_kind": "image"}}),
    N("names tove, media_kind video", "tove", "", people=("tove",), req={"filter": {"media_kind": "video"}}),
]


def test_scenario_names_are_unique():
    names = [s.name for s in SCENARIOS]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: s.name)
async def test_scenario(sc, client, users, engine, flib):
    problems = await ts.run(client, users, engine, flib, sc)
    assert not problems, f"{sc.name}\nrequest: {sc.body}\n" + "\n".join(problems)


def _keys(world, items):
    back = {v: k for k, v in world.ids.items()}
    return sorted(back[i["id"]] for i in items)


async def _query(client, users, flt, user="ann"):
    r = await client.post("/assets/query", headers=users[user][1], json={"filter": flt, "limit": 500})
    assert r.status_code == 200, r.text
    return r.json()["items"]


async def _person(client, users, person_id):
    r = await client.get(f"/people/{person_id}", headers=users["ann"][1])
    assert r.status_code == 200, r.text
    return r.json()


def _counts(p):
    return (p["photo_count"], p["video_count"], p["probable_video_count"])


async def test_a_person_found_only_in_a_video(client, users, flib):
    ulf = flib.persons[vfw.ULF]
    assert _keys(flib, await _query(client, users, {"person_ids": [ulf]})) == ["kv2"]
    assert _keys(flib, await _query(client, users, {"person_ids": [ulf], "media_kind": "image"})) == []
    assert _counts(await _person(client, users, ulf)) == (0, 1, 0)  # the hidden video is not counted
    r = await client.get("/faces", headers=users["ann"][1], params={"person_id": ulf, "status": "confirmed"})
    assert sorted(f["asset_id"] for f in r.json()["items"]) == [flib.ids["kv2"]]  # the hidden one is not listed
    assert all(f["video_ms"] == 1000 and f["video_track"] == 0 for f in r.json()["items"])


async def test_video_faces_are_never_counted_as_photos(client, users, flib):
    tove = flib.persons[vfw.TOVE]
    p = await _person(client, users, tove)
    assert _counts(p) == (1, 0, 1) and p["confirmed_count"] == 1 and p["suggested_count"] == 1
    assert _keys(flib, await _query(client, users, {"person_ids": [tove], "media_kind": "image"})) == ["k1"]
    assert _keys(flib, await _query(client, users, {"person_ids": [tove]})) == ["k1"]
    assert _keys(flib, await _query(client, users, {"person_ids": [tove], "include_probable_videos": True})) == [
        "k1", "kv1"]
    assert _keys(flib, await _query(client, users, {"person_ids": [tove], "include_suggested_people": True})) == [
        "k1", "kv3"]
    r = await client.post("/search", headers=users["ann"][1], json={"query": "tove"})
    assert _keys(flib, [i["asset"] for i in r.json()["items"]]) == ["k1"] and r.json()["total"] == 1


async def test_video_faces_are_never_in_groups(client, users, flib):
    r = await client.get("/face-clusters", headers=users["ann"][1])
    items = r.json()["items"]
    assert [(g["face_count"], g["photo_count"]) for g in items] == [(2, 2)]
    ids = set(items[0]["sample_face_ids"])
    faces = (await client.get("/faces", headers=users["ann"][1], params={"status": "none", "ungrouped": "true"})).json()["items"]
    assert faces == []  # k3 and k4 are grouped, kv5's face is a video face
    undecided = (await client.get("/faces", headers=users["ann"][1],
                                  params={"asset_id": flib.ids["kv5"], "undecided": "true"})).json()["items"]
    assert len(undecided) == 1 and undecided[0]["cluster_id"] is None and undecided[0]["id"] not in ids
    k3 = (await client.get("/faces", headers=users["ann"][1], params={"asset_id": flib.ids["k3"]})).json()["items"][0]
    in_group = (await client.get("/faces", headers=users["ann"][1],
                                 params={"cluster_id": k3["cluster_id"], "undecided": "true"})).json()["items"]
    assert sorted(f["asset_id"] for f in in_group) == sorted([flib.ids["k3"], flib.ids["k4"]])


async def test_a_confirmed_video_face_replaces_the_guess_and_clearing_it_brings_it_back(client, users, engine, flib):
    ann = users["ann"][1]
    tove, kv1 = flib.persons[vfw.TOVE], flib.ids["kv1"]
    m = flib.face_model

    async def probable():  # the search: names never take a guess
        j = (await client.post("/search", headers=ann, json={"query": "tove"})).json()
        return {i["asset"]["id"]: i["asset"]["probable_person_ids"] for i in j["items"]}

    async def review():  # the review list of her guesses
        items = await _query(client, users, {"person_ids": [tove], "include_probable_videos": True})
        return {i["id"]: i["probable_person_ids"] for i in items}

    assert await probable() == {flib.ids["k1"]: []}
    assert await review() == {flib.ids["k1"]: [], kv1: [tove]}
    assert _counts(await _person(client, users, tove)) == (1, 0, 1)
    face_id = await vfw.add_video_face(engine, kv1, m, ms=4000)
    face = (await client.get("/faces", headers=ann, params={"asset_id": kv1})).json()["items"][0]
    r = await client.post("/faces/decisions", headers=ann, json={"decisions": [
        {"face_id": face_id, "revision": face["revision"], "action": "confirm", "person_id": tove}]})
    assert r.json()["results"][0]["result"] == "applied"
    try:
        assert await probable() == {flib.ids["k1"]: [], kv1: []}  # listed now: a confirmed face, no longer a guess
        assert _counts(await _person(client, users, tove)) == (1, 1, 0)
        assert _keys(flib, await _query(client, users, {"person_ids": [tove], "media_kind": "video"})) == ["kv1"]
        await run_rule(engine)  # the rule never turns the confirmation back into a guess
        assert _counts(await _person(client, users, tove)) == (1, 1, 0)
        face = (await client.get("/faces", headers=ann, params={"asset_id": kv1})).json()["items"][0]
        await client.post("/faces/decisions", headers=ann, json={"decisions": [
            {"face_id": face_id, "revision": face["revision"], "action": "clear"}]})
        await run_rule(engine)
        assert await probable() == {flib.ids["k1"]: []}
        assert await review() == {flib.ids["k1"]: [], kv1: [tove]}
        assert _counts(await _person(client, users, tove)) == (1, 0, 1)
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL session_replication_role = replica"))
            await conn.execute(text("DELETE FROM faces WHERE id = :f"), {"f": face_id})
        await run_rule(engine)
