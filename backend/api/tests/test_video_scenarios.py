"""Search scenarios with videos (agents.md, section 8; docs/architecture.md, "Videos").

A fixed, invented library (video_world.py) with exact counts and files. The scenarios of
test_search_scenarios.py have no videos and must not change; videos live only here.

Library (7 visible photos or videos, 2 videos nobody sees):
  p1 p2  photos, tag "Tide Pool"; p1 also shows Orla Fenwick and has a tiny kelp similarity (.02)
  p3     photo, meaning only: kelp .6
  p4     photo in the folder "Reel Shelf"
  v1     video low_tide.mp4, tag "Tide Pool"
  v2     video pelican_dive.mov (file name), folder "Reel Shelf"
  v3     video dune_walk.mp4, folder "Reel Shelf", place "Brindle Cove", no date
  v4     video in an [Originals] folder: hidden; tag "Tide Pool"
  v5     video whose file is gone; tag "Tide Pool"
Dates: p1 p2 p3 v1 in 2020; p4 v2 in 2021; v3 undated.
"""

from __future__ import annotations

import pytest

from backend.api.tests import search_world as sw
from backend.api.tests import test_search_scenarios as ts
from backend.api.tests import video_world as vw
from backend.api.tests.test_search_scenarios import M, N, S, T, q

pytestmark = pytest.mark.usefixtures("vlib")


@pytest.fixture(scope="module")
async def vlib(engine, users):
    with vw.video_library_constants():
        world = await sw.build(engine, users)
        yield world
        await sw.reset_library(engine)


def VIDEO(name, flt, found, **kw):
    return T(name, "tide pool", found, req={"filter": flt}, other="tide pool", **kw)


SCENARIOS: list[S] = [
    # a tag shared by photos and a video: text search lists all, the video by its tag
    T("tag shared by photos and a video", "tide pool", "p1 p2 v1", kind="tag"),
    VIDEO("same tag, only images", {"media_kind": "image"}, "p1 p2", kind="tag"),
    VIDEO("same tag, only videos", {"media_kind": "video"}, "v1", kind="tag"),
    VIDEO("same tag, media_kind all", {"media_kind": "all"}, "p1 p2 v1", kind="tag"),
    # file and folder names
    T("video found by file name", "pelican", "v2", kind="file_name"),
    T("video found by its file name with the extension", "low_tide.mp4", "v1", kind="file_name", other="low_tide.mp4"),
    T("folder name finds photos and videos", "shelf", "p4 v2 v3", kind="file_name"),
    T("folder name, only videos", "shelf", "v2 v3", kind="file_name", req={"filter": {"media_kind": "video"}}),
    T("folder name, only images", "shelf", "p4", kind="file_name", req={"filter": {"media_kind": "image"}}),
    # place
    T("video found by its place", "brindle", "v3", kind="place"),
    # hidden original and missing file: never found, also not by their own names
    T("hidden original video: not found by its name", "ghost", ""),
    T("video whose file is gone: not found by its name", "lost", ""),
    S("hidden original video: the admin finds it by tag with versions all",
      q("tide pool", filter={"versions": "all"}), "p1 p2 v1 v4", status="worker_offline", other="tide pool",
      user="root", kind="tag"),
    T("hidden original video: the tag does not find it for a member", "tide pool", "p1 p2 v1", kind="tag",
      req={"filter": {"versions": "latest"}}),
    # meaning only: a video has no embedding, so it is never found by meaning
    M("meaning word: the photo, never a video", "kelp", "p3", kind="meaning", weak=0),
    M("meaning word with media_kind video: nothing", "kelp", "", req={"filter": {"media_kind": "video"}}),
    # names only: a video has no faces
    N("a person: only the photo", "orla", "p1", people=("orla",)),
    N("a person with media_kind video: nobody", "orla", "", people=("orla",), req={"filter": {"media_kind": "video"}}),
    N("person_any through a filter", "orla", "p1", people=("orla",),
      req={"filter": {"person_any": [["@person:Orla Fenwick"]]}}),
]


def test_scenario_names_are_unique():
    names = [s.name for s in SCENARIOS]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: s.name)
async def test_scenario(sc, client, users, engine, vlib):
    problems = await ts.run(client, users, engine, vlib, sc)
    assert not problems, f"{sc.name}\nrequest: {sc.body}\n" + "\n".join(problems)


@pytest.mark.parametrize("user", ["ann", "bob", "root"])
async def test_members_and_admin_find_the_same_videos(user, client, users, engine, vlib):
    rows = [s for s in SCENARIOS if s.name in {"tag shared by photos and a video", "folder name finds photos and videos"}]
    import dataclasses

    failing = await ts.run_all(client, users, engine, vlib, [dataclasses.replace(s, user=user) for s in rows])
    assert not failing, failing


# ---- queryAssets and getTimeline counts

async def _query(client, users, flt, user="ann"):
    r = await client.post("/assets/query", headers=users[user][1], json={"filter": flt, "limit": 500})
    assert r.status_code == 200, r.text
    return r.json()["items"]


async def _timeline(client, users, flt, group_by="year"):
    r = await client.post("/assets/timeline", headers=users["ann"][1], json={"filter": flt, "group_by": group_by})
    assert r.status_code == 200, r.text
    return r.json()


def _keys(world, items):
    back = {v: k for k, v in world.ids.items()}
    return sorted(back[i["id"]] for i in items)


@pytest.mark.parametrize(
    "flt, want",
    [
        ({}, "p1 p2 p3 p4 v1 v2 v3"),
        ({"media_kind": "all"}, "p1 p2 p3 p4 v1 v2 v3"),
        ({"media_kind": "image"}, "p1 p2 p3 p4"),
        ({"media_kind": "video"}, "v1 v2 v3"),
        ({"media_kind": "video", "undated": True}, "v3"),
        ({"media_kind": "video", "taken_from": "2021-01-01"}, "v2"),
        ({"media_kind": "video", "has_location": True}, "v3"),
        ({"media_kind": "video", "unreadable": True}, ""),
    ],
)
async def test_query_assets_media_kind(client, users, vlib, flt, want):
    got = _keys(vlib, await _query(client, users, flt))
    assert got == sorted(want.split()), flt


async def test_asset_summary_has_type_and_duration(client, users, vlib):
    items = {i["id"]: i for i in await _query(client, users, {})}
    v1, p1 = items[vlib.ids["v1"]], items[vlib.ids["p1"]]
    assert (v1["asset_type"], v1["duration_ms"]) == ("video", 42_000)
    assert (p1["asset_type"], p1["duration_ms"]) == ("image", None)


async def test_timeline_counts_videos(client, users, vlib):
    t = await _timeline(client, users, {})
    assert [(b["period"], b["count"], b["video_count"]) for b in t["buckets"]] == [
        ("2021", 2, 1), ("2020", 4, 1)]
    assert (t["undated_count"], t["undated_video_count"]) == (1, 1)
    t = await _timeline(client, users, {"media_kind": "video"})
    assert [(b["period"], b["count"], b["video_count"]) for b in t["buckets"]] == [("2021", 1, 1), ("2020", 1, 1)]
    assert (t["undated_count"], t["undated_video_count"]) == (1, 1)
    t = await _timeline(client, users, {"media_kind": "image"})
    assert [(b["period"], b["count"], b["video_count"]) for b in t["buckets"]] == [("2021", 1, 0), ("2020", 3, 0)]
    assert (t["undated_count"], t["undated_video_count"]) == (0, 0)


async def test_timeline_total_equals_the_list(client, users, vlib):
    for flt in ({}, {"media_kind": "video"}, {"media_kind": "image"}):
        t = await _timeline(client, users, flt)
        total = sum(b["count"] for b in t["buckets"]) + t["undated_count"]
        assert total == len(await _query(client, users, flt)), flt


async def test_a_saved_view_keeps_media_kind(client, users, vlib):
    h = users["ann"][1]
    r = await client.post("/saved-views", headers=h, json={"name": "only clips", "filter": {"media_kind": "video"}})
    assert r.status_code == 201, r.text
    assert r.json()["filter"] == {"media_kind": "video"}
    await client.delete(f"/saved-views/{r.json()['id']}", headers=h)


async def test_similar_photos_of_a_video_is_empty(client, users, vlib):
    r = await client.get(f"/assets/{vlib.ids['v1']}/similar", headers=users["ann"][1])
    assert r.status_code == 200 and r.json()["items"] == []
