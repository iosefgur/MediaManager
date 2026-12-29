"""Search scenarios of "People in videos" (agents.md, section 8; docs/architecture.md, "People in
videos", "Search scenarios"): exact counts and exact files, in an invented library of their own
(video_people_world.py) so that no existing scenario finds its files. The scenarios of
test_search_scenarios.py and test_video_scenarios.py are not changed.

Names are keys of video_people_world.LIBRARY; the expected results are those of the table in the
architecture section.
"""

from __future__ import annotations

import pytest

from backend.api.tests import test_search_scenarios as ts
from backend.api.tests import video_people_world as vpw
from backend.api.tests.test_search_scenarios import N, S, T, q

pytestmark = pytest.mark.usefixtures("plib")


@pytest.fixture(scope="module")
async def plib(engine, users):
    world = await vpw.build(engine, users)
    yield world
    await vpw.reset(engine)


# Group 1 is by score, then newest first: the three videos and three photos of Orla, by time of day.
SCENARIOS: list[S] = [
    N("names orla: photos, not the guesses", "orla", "h2 h1 l1", people=("orla",), ordered=True,
      kind="person"),
    N("names orla, media_kind video", "orla", "", people=("orla",), ordered=True,
      req={"filter": {"media_kind": "video"}}),
    N("names orla, media_kind image", "orla", "h2 h1 l1", people=("orla",), ordered=True,
      req={"filter": {"media_kind": "image"}}),
    N("names orla and bram: the photo only", "orla and bram", "h2",
      people=("orla", "bram"), ordered=True),
    N("names bram", "bram", "h2", people=("bram",), ordered=True),
    N("names cass: her only face is on a hidden photo", "cass", "", people=("cass",)),
    N("names orla with person_any of Bram", "orla", "h2", people=("orla",), ordered=True,
      req={"filter": {"person_any": [["@person:Bram Voss"]]}}),
    N("names orla in one folder", "orla", "h2 h1", people=("orla",), ordered=True,
      req={"filter": {"folder_id": "@folder:Harbour Steps"}}),
    N("names orla in the other folder", "orla", "l1", people=("orla",), ordered=True,
      req={"filter": {"folder_id": "@folder:Lantern Row"}}),
    N("names orla, only the day", "orla", "h2 h1 l1", people=("orla",), ordered=True,
      req={"filter": {"taken_from": "2024-06-01", "taken_to": "2024-06-01"}}),
    N("names orla, another day", "orla", "", people=("orla",),
      req={"filter": {"taken_from": "2024-06-02", "taken_to": "2024-06-02"}}),
    # not a name of a person: text only
    T("a file name finds a video that has no people", "hv2", "hv2", kind="file_name", status="not_ready"),
    T("a folder name finds its video", "quay", "qv1", kind="file_name", status="not_ready"),
]


def test_scenario_names_are_unique():
    names = [s.name for s in SCENARIOS]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: s.name)
async def test_scenario(sc, client, users, engine, plib):
    problems = await ts.run(client, users, engine, plib, sc)
    assert not problems, f"{sc.name}\nrequest: {sc.body}\n" + "\n".join(problems)


def _keys(world, items):
    back = {v: k for k, v in world.ids.items()}
    return sorted(back[i["id"]] for i in items)


async def _query(client, users, flt, user="ann"):
    r = await client.post("/assets/query", headers=users[user][1], json={"filter": flt, "limit": 500})
    assert r.status_code == 200, r.text
    return r.json()["items"]


async def _search(client, users, query, flt=None, user="ann"):
    r = await client.post("/search", headers=users[user][1], json={"query": query, "filter": flt or {}})
    assert r.status_code == 200, r.text
    return r.json()


async def _person(client, users, person_id):
    r = await client.get(f"/people/{person_id}", headers=users["ann"][1])
    assert r.status_code == 200, r.text
    return r.json()


async def test_probable_person_ids_in_the_results(client, users, plib):
    orla, bram = plib.persons[vpw.ORLA], plib.persons[vpw.BRAM]
    back = {v: k for k, v in plib.ids.items()}
    j = await _search(client, users, "orla")
    guesses = {back[i["asset"]["id"]]: i["asset"]["probable_person_ids"] for i in j["items"]}
    assert guesses == {"h1": [], "h2": [], "l1": []}
    assert all(i["matched"] == ["person"] for i in j["items"])
    # the guesses are still listed, in the review list (include_probable_videos)
    items = await _query(client, users, {"person_ids": [orla], "include_probable_videos": True})
    guesses = {back[i["id"]]: i["probable_person_ids"] for i in items}
    assert guesses == {"h1": [], "h2": [], "hv1": sorted([orla, bram]), "hv3": sorted([orla, bram]),
                       "l1": [], "lv1": [orla]}


async def test_person_filter_lists_the_same_files_as_the_search(client, users, plib):
    bram, orla = plib.persons[vpw.BRAM], plib.persons[vpw.ORLA]
    cass = plib.persons[vpw.CASS]
    for flt, want in (
        ({"person_ids": [bram]}, "h2"),
        ({"person_ids": [bram], "media_kind": "video"}, ""),
        ({"person_ids": [bram], "media_kind": "image"}, "h2"),
        ({"person_ids": [orla, bram]}, "h2"),
        ({"person_any": [[bram, orla]]}, "h1 h2 l1"),
        ({"person_any": [[orla], [bram]]}, "h2"),
        ({"person_ids": [orla], "include_suggested_people": True}, "h1 h2 l1"),
        ({"person_ids": [cass]}, ""),
        # with the guesses: the old results
        ({"person_ids": [bram], "include_probable_videos": True}, "h2 hv1 hv3"),
        ({"person_ids": [bram], "media_kind": "video", "include_probable_videos": True}, "hv1 hv3"),
        ({"person_ids": [bram], "media_kind": "image", "include_probable_videos": True}, "h2"),
        ({"person_ids": [orla, bram], "include_probable_videos": True}, "h2 hv1 hv3"),
        ({"person_any": [[bram, orla]], "include_probable_videos": True}, "h1 h2 hv1 hv3 l1 lv1"),
        ({"person_any": [[orla], [bram]], "include_probable_videos": True}, "h2 hv1 hv3"),
        ({"person_ids": [orla], "include_suggested_people": True, "include_probable_videos": True},
         "h1 h2 hv1 hv3 l1 lv1"),
        ({"person_ids": [cass], "include_probable_videos": True}, ""),
    ):
        assert _keys(plib, await _query(client, users, flt)) == sorted(want.split()), flt


async def test_names_never_take_the_guesses(client, users, plib):
    j = await _search(client, users, "orla", {"include_probable_videos": True})
    assert _keys(plib, [i["asset"] for i in j["items"]]) == sorted("h2 h1 l1".split())


async def test_person_counts(client, users, plib):
    bram = await _person(client, users, plib.persons[vpw.BRAM])
    assert (bram["photo_count"], bram["video_count"], bram["probable_video_count"]) == (1, 0, 2)
    orla = await _person(client, users, plib.persons[vpw.ORLA])
    assert (orla["photo_count"], orla["video_count"], orla["probable_video_count"]) == (3, 0, 3)
    cass = await _person(client, users, plib.persons[vpw.CASS])
    assert (cass["photo_count"], cass["video_count"], cass["probable_video_count"]) == (0, 0, 0)
    listed = {p["id"]: p for p in (await client.get("/people", headers=users["ann"][1])).json()["items"]}
    assert listed[bram["id"]] == bram and listed[orla["id"]] == orla


async def test_counts_equal_the_filter(client, users, plib):
    for name in (vpw.ORLA, vpw.BRAM, vpw.CASS):
        p = await _person(client, users, plib.persons[name])
        for kind, field in (("image", "photo_count"), ("video", "video_count")):
            n = len(await _query(client, users, {"person_ids": [p["id"]], "media_kind": kind}))
            assert p[field] == n, (name, kind)
        both = len(await _query(client, users, {"person_ids": [p["id"]], "media_kind": "video",
                                                "include_probable_videos": True}))
        assert p["video_count"] + p["probable_video_count"] == both, name


async def test_the_borrowed_place(client, users, plib):
    box = {"bbox": [33.99, 31.99, 34.01, 32.01]}
    assert _keys(plib, await _query(client, users, box)) == sorted("h1 h2 hv1 hv3".split())
    got = {}
    for key in ("hv1", "hv3", "lv1", "hv2", "qv1", "hv4"):
        d = (await client.get(f"/assets/{plib.ids[key]}", headers=users["ann"][1])).json()
        got[key] = d["location"]
    for key in ("hv1", "hv3"):
        assert got[key]["source"] == "same_folder_photos" and got[key]["is_approximate"] is True
        assert got[key]["place"] is None
    assert (round(got["hv3"]["lat"], 5), round(got["hv3"]["lon"], 5)) == (32.00217, 34.0)  # one located photo
    assert round(got["hv1"]["lat"], 5) == round((32.0 + 32.00217) / 2, 5)  # the middle of two
    assert got["lv1"] is None  # the places 5.5 km apart disagree
    assert got["hv2"] is None and got["qv1"] is None and got["hv4"] is None
    # the filter has_location says the same
    assert _keys(plib, await _query(client, users, {"media_kind": "video", "has_location": True})) == ["hv1", "hv3"]


@pytest.mark.parametrize("user", ["ann", "bob", "root"])
async def test_members_and_admin_find_the_same(user, client, users, engine, plib):
    import dataclasses

    rows = [dataclasses.replace(s, user=user) for s in SCENARIOS[:4]]
    failing = await ts.run_all(client, users, engine, plib, rows)
    assert not failing, failing


# ---- decisions change the search, and the undo puts it back (run in this order; each one undoes itself)

async def _decide(client, users, action, assets, persons, user="ann"):
    r = await client.post("/assets/bulk-video-people", headers=users[user][1],
                          json={"asset_ids": [plib_id for plib_id in assets], "person_ids": persons, "action": action})
    assert r.status_code == 200, r.text
    return r.json()


async def test_removing_a_guess_and_undoing_it(client, users, engine, plib):
    orla = plib.persons[vpw.ORLA]
    after_remove = S("names orla after removing her from hv1", q("orla"), "h2 h1 l1", status="not_needed",
                     other="", people=("orla",), ordered=True)
    back_again = S("names orla after the undo", q("orla"), "h2 h1 l1", status="not_needed",
                   other="", people=("orla",), ordered=True)
    res = await _decide(client, users, "remove", [plib.ids["hv1"]], [orla])
    assert (res["matched"], res["changed"], res["skipped"]) == (1, 1, 0) and res["change_id"]
    await vpw.run_rule(engine)  # the rule never brings a removed person back
    assert not await ts.run(client, users, engine, plib, after_remove)
    o = await _person(client, users, orla)
    assert (o["video_count"], o["probable_video_count"]) == (0, 2)
    assert _keys(plib, await _query(client, users, {"person_ids": [orla], "include_probable_videos": True})) == sorted(
        "h1 h2 hv3 l1 lv1".split())
    undo = await client.post(f"/changes/{res['change_id']}/undo", headers=users["ann"][1])
    assert undo.status_code == 200 and undo.json()["changed"] == 1, undo.text
    await vpw.run_rule(engine)
    assert not await ts.run(client, users, engine, plib, back_again)
    assert _keys(plib, await _query(client, users, {"person_ids": [orla], "include_probable_videos": True})) == sorted(
        "h1 h2 hv1 hv3 l1 lv1".split())
    assert (await _person(client, users, orla))["probable_video_count"] == 3
    d = (await client.get(f"/assets/{plib.ids['hv1']}", headers=users["ann"][1])).json()
    assert sorted(p["person_id"] for p in d["video_people"] if p["status"] == "probable") == sorted(
        [orla, plib.persons[vpw.BRAM]])


async def test_confirming_a_person_by_hand_and_undoing_it(client, users, engine, plib):
    cass = plib.persons[vpw.CASS]
    res = await _decide(client, users, "confirm", [plib.ids["qv1"]], [cass])
    assert res["changed"] == 1
    try:
        found = await ts.run(client, users, engine, plib,
                             N("names cass: the video she was added to", "cass", "qv1", people=("cass",), ordered=True))
        assert not found
        j = await _search(client, users, "cass")
        assert [i["asset"]["probable_person_ids"] for i in j["items"]] == [[]]  # confirmed: not a guess
        c = await _person(client, users, cass)
        assert (c["photo_count"], c["video_count"], c["probable_video_count"]) == (0, 1, 0)
    finally:
        undo = await client.post(f"/changes/{res['change_id']}/undo", headers=users["ann"][1])
        assert undo.status_code == 200
    assert (await _person(client, users, cass))["video_count"] == 0
