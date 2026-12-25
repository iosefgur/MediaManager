"""Playing videos inside the app, server side: `createStreamLink` and `streamVideo` with kind
`playback`, `AssetSummary.playback`, and `reprocessAssets` for `make_playback`
(docs/architecture.md, "Playback copies", "Playing in the app"). Synthetic data only.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.api.tests.test_assets import asset, folder
from backend.api.tests.video_world import video_asset
from backend.core.playback import playback_path

COPY = bytes(range(256)) * 16  # 4096 bytes: every byte tells where it is
PATTERN = re.compile(r"^/api/v1/stream/[A-Za-z0-9_-]{43}/[^/]+$")
KEYS = ["ready", "pending", "failed", "orphan", "image", "hidden"]


def H(users, name):
    return users[name][1]


@pytest.fixture
async def pw(engine, settings, users, app):
    """Videos in every playback state, each with an original that is not on the disk."""
    ids: dict[str, int] = {}
    hashes: dict[str, bytes] = {}
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'make_playback'"))
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        top = await folder(conn, root, "PlaybackApi")
        orig = await folder(conn, top, "[Originals]")
        ids.update(top=top, orig=orig)
        when = datetime(2012, 5, 5, 10, 0)
        for key, name in (("ready", "old home movie.avi"), ("pending", "waiting.mpg"), ("failed", "broken.avi"),
                          ("orphan", "no_source.avi")):
            ids[key], hashes[key] = await video_asset(
                conn, top, name, when, size=1000, status="missing" if key == "orphan" else "present")
        ids["hidden"], hashes["hidden"] = await video_asset(conn, orig, "hidden.avi", when)
        ids["image"], _ = await asset(conn, top, "pic.jpg", when)
        await conn.execute(text("UPDATE assets SET playback_at = now() WHERE id = ANY(CAST(:i AS bigint[]))"),
                           {"i": [ids["ready"], ids["orphan"], ids["hidden"]]})
        await conn.execute(text("UPDATE assets SET playback_error = 'cannot_convert' WHERE id = :i"), {"i": ids["failed"]})
    for key in ("ready", "orphan", "hidden"):
        path = playback_path(settings.data_dir, hashes[key])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(COPY)
    ids["_hashes"] = hashes  # type: ignore[assignment]
    yield ids
    names = [ids[k] for k in KEYS]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'make_playback'"))
        await conn.execute(text("DELETE FROM asset_files WHERE asset_id = ANY(CAST(:i AS bigint[]))"), {"i": names})
        await conn.execute(text("DELETE FROM assets WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": names})
        await conn.execute(text("DELETE FROM folders WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": [ids["orig"], ids["top"]]})


async def plink(client, users, pw, key, user="ann", body=None):
    r = await client.post(f"/assets/{pw[key]}/stream-link", headers=H(users, user), json=body or {"kind": "playback"})
    assert r.status_code == 201, r.text
    return r.json()


def path_of(j) -> str:
    return j["url_path"].removeprefix("/api/v1")


async def playback_at_micros(engine, aid) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text(
            "SELECT (extract(epoch FROM playback_at) * 1000000)::bigint FROM assets WHERE id = :i"), {"i": aid})).scalar_one()


# ---------------------------------------------------------------- createStreamLink

async def test_playback_link_names_the_file_with_mp4(client, users, engine, pw):
    j = await plink(client, users, pw, "ready")
    assert PATTERN.match(j["url_path"]) and j["url_path"].endswith("/old%20home%20movie.mp4")
    token = j["url_path"].split("/")[4]
    async with engine.connect() as conn:
        kind = (await conn.execute(text("SELECT kind FROM stream_links WHERE token_hash = :h"),
                                   {"h": hashlib.sha256(token.encode()).digest()})).scalar_one()
    assert kind == "playback"
    j = await client.post(f"/assets/{pw['ready']}/stream-link", headers=H(users, "ann"), json={"kind": "original"})
    assert j.status_code == 201 and j.json()["url_path"].endswith("/old%20home%20movie.avi")  # the original link


async def test_default_kind_is_original_with_or_without_a_body(client, users, engine, pw):
    for kwargs in ({}, {"json": {}}):
        r = await client.post(f"/assets/{pw['ready']}/stream-link", headers=H(users, "ann"), **kwargs)
        assert r.status_code == 201, r.text
        token = r.json()["url_path"].split("/")[4]
        async with engine.connect() as conn:
            kind = (await conn.execute(text("SELECT kind FROM stream_links WHERE token_hash = :h"),
                                       {"h": hashlib.sha256(token.encode()).digest()})).scalar_one()
        assert kind == "original"


@pytest.mark.parametrize("key, state", [("pending", "pending"), ("failed", "failed")])
async def test_link_before_the_copy_is_ready(client, users, pw, key, state):
    r = await client.post(f"/assets/{pw[key]}/stream-link", headers=H(users, "ann"), json={"kind": "playback"})
    assert r.status_code == 404
    body = r.json()
    assert body["code"] == "playback_not_ready" and body["details"] == {"playback": state}


async def test_link_errors(client, users, pw):
    h = H(users, "ann")
    r = await client.post(f"/assets/{pw['image']}/stream-link", headers=h, json={"kind": "playback"})
    assert (r.status_code, r.json()["code"]) == (409, "not_a_video")
    assert (await client.post(f"/assets/{pw['hidden']}/stream-link", headers=h, json={"kind": "playback"})).status_code == 404
    assert (await client.post(f"/assets/{pw['ready']}/stream-link", headers=h, json={"kind": "nonsense"})).status_code == 422
    assert (await client.post(f"/assets/{pw['ready']}/stream-link", headers=h, json={"kind": "playback", "x": 1})).status_code == 422
    assert (await client.post(f"/assets/{pw['ready']}/stream-link", json={"kind": "playback"})).status_code == 401


async def test_playback_needs_no_present_original(client, users, pw):
    j = await plink(client, users, pw, "orphan")  # its only file is missing
    r = await client.get(path_of(j))
    assert r.status_code == 200 and r.content == COPY
    r = await client.post(f"/assets/{pw['orphan']}/stream-link", headers=H(users, "ann"))
    assert (r.status_code, r.json()["code"]) == (409, "file_missing")  # the original link still needs the file


# ---------------------------------------------------------------- streamVideo

async def test_the_copy_is_sent_whole_with_range_and_its_own_etag(client, users, engine, pw):
    p = path_of(await plink(client, users, pw, "ready"))
    micros = await playback_at_micros(engine, pw["ready"])
    etag = f'"{pw["_hashes"]["ready"].hex()}-{micros}"'
    r = await client.get(p)  # no Authorization header, like the app's shell
    assert r.status_code == 200 and r.content == COPY
    assert r.headers["content-type"] == "video/mp4" and r.headers["accept-ranges"] == "bytes"
    assert r.headers["etag"] == etag and r.headers["cache-control"] == "private, no-store"
    assert r.headers["content-disposition"].startswith('inline; filename="old home movie.mp4"')
    for header, first, last in (("bytes=0-9", 0, 9), ("bytes=4000-", 4000, 4095), ("bytes=-10", 4086, 4095),
                                ("bytes=100-4000000", 100, 4095)):
        r = await client.get(p, headers={"Range": header})
        assert r.status_code == 206 and r.content == COPY[first:last + 1], header
        assert r.headers["content-range"] == f"bytes {first}-{last}/{len(COPY)}"
    r = await client.get(p, headers={"Range": "bytes=4096-"})
    assert r.status_code == 416 and r.headers["content-range"] == f"bytes */{len(COPY)}"
    assert (await client.get(p, headers={"Range": "bytes=0-9", "If-Range": etag})).status_code == 206
    old = f'"{pw["_hashes"]["ready"].hex()}"'  # the ETag of an original, or of an older copy
    r = await client.get(p, headers={"Range": "bytes=0-9", "If-Range": old})
    assert (r.status_code, r.content) == (200, COPY)
    r = await client.head(p, headers={"Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == b"" and r.headers["content-length"] == "10"
    assert r.headers["content-type"] == "video/mp4"


async def test_a_copy_made_again_has_another_etag(client, users, engine, pw):
    p = path_of(await plink(client, users, pw, "ready"))
    first = (await client.head(p)).headers["etag"]
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE assets SET playback_at = playback_at + interval '1 second' WHERE id = :i"), {"i": pw["ready"]})
    second = (await client.head(p)).headers["etag"]
    assert first != second
    r = await client.get(p, headers={"Range": "bytes=0-9", "If-Range": first})
    assert (r.status_code, r.content) == (200, COPY)  # never mixes an old and a new copy


async def test_the_link_stops_when_the_copy_is_made_again(client, users, engine, pw):
    p = path_of(await plink(client, users, pw, "ready"))
    async with engine.begin() as conn:  # reprocessAssets clears both columns
        await conn.execute(text("UPDATE assets SET playback_at = NULL WHERE id = :i"), {"i": pw["ready"]})
    r = await client.get(p)
    assert r.status_code == 404 and r.json()["code"] == "playback_not_ready"
    assert r.json()["details"] == {"playback": "pending"}
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE assets SET playback_error = 'timed_out' WHERE id = :i"), {"i": pw["ready"]})
    assert (await client.get(p)).json()["details"] == {"playback": "failed"}


async def test_a_gone_file_is_marked_pending_and_made_again(client, users, engine, settings, pw):
    p = path_of(await plink(client, users, pw, "ready"))
    playback_path(settings.data_dir, pw["_hashes"]["ready"]).unlink()
    r = await client.get(p)
    assert r.status_code == 404 and r.json()["code"] == "playback_not_ready"
    async with engine.connect() as conn:
        at = (await conn.execute(text("SELECT playback_at FROM assets WHERE id = :i"), {"i": pw["ready"]})).scalar_one()
        jobs = (await conn.execute(text("SELECT status FROM jobs WHERE job_type = 'make_playback' AND asset_id = :i"),
                                   {"i": pw["ready"]})).scalars().all()
    assert at is None and jobs == ["queued"]
    r = await client.get(p)
    assert r.status_code == 404 and r.json()["details"] == {"playback": "pending"}
    async with engine.connect() as conn:  # not queued twice
        n = (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'make_playback' AND asset_id = :i"),
                                {"i": pw["ready"]})).scalar_one()
    assert n == 1


async def test_a_hidden_video_and_a_dead_link_are_refused(client, users, engine, pw):
    p = path_of(await plink(client, users, pw, "ready"))
    async with engine.begin() as conn:  # the video becomes hidden: every file in [Originals]
        await conn.execute(text("UPDATE asset_files SET folder_id = :o, folder_path = (SELECT relative_path FROM folders WHERE id = :o)"
                                " WHERE asset_id = :i"), {"o": pw["orig"], "i": pw["ready"]})
    assert (await client.get(p)).status_code == 404
    bad = await client.get(f"/stream/{'B' * 43}/x.mp4")
    assert (bad.status_code, bad.json()["code"]) == (401, "unauthenticated")


# ---------------------------------------------------------------- AssetSummary.playback

async def test_summary_shows_the_state_of_the_copy(client, users, pw):
    h = H(users, "ann")
    for key, want in (("ready", "ready"), ("pending", "pending"), ("failed", "failed"), ("image", None)):
        r = await client.get(f"/assets/{pw[key]}", headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["playback"] == want, key
    listed = (await client.post("/assets/query", headers=h, json={"filter": {"folder_id": pw["top"]}, "limit": 100})).json()["items"]
    states = {a["id"]: a["playback"] for a in listed if a["id"] in {pw[k] for k in ("ready", "pending", "failed", "image")}}
    assert states == {pw["ready"]: "ready", pw["pending"]: "pending", pw["failed"]: "failed", pw["image"]: None}


# ---------------------------------------------------------------- reprocessAssets

async def test_reprocess_makes_the_copy_again_for_videos_only(client, users, engine, pw):
    body = {"job_type": "make_playback", "selection": {"asset_ids": [pw["ready"], pw["failed"], pw["image"]]}}
    assert (await client.post("/jobs/reprocess", headers=H(users, "ann"), json=body)).status_code == 403
    r = await client.post("/jobs/reprocess", headers=H(users, "root"), json=body)
    assert r.status_code == 202, r.text
    assert r.json() == {"matched": 3, "changed": 2, "skipped": 1}
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT id, playback_at, playback_error FROM assets WHERE id = ANY(CAST(:i AS bigint[]))"),
                                   {"i": [pw["ready"], pw["failed"], pw["image"]]})).all()
        jobs = set((await conn.execute(text("SELECT asset_id FROM jobs WHERE job_type = 'make_playback' AND status = 'queued'"))).scalars())
    assert {r.id: (r.playback_at, r.playback_error) for r in rows} == {pw[k]: (None, None) for k in ("ready", "failed", "image")}
    assert {pw["ready"], pw["failed"]} <= jobs and pw["image"] not in jobs
    assert (await client.get(f"/assets/{pw['failed']}", headers=H(users, "ann"))).json()["playback"] == "pending"
    again = await client.post("/jobs/reprocess", headers=H(users, "root"), json=body)  # a live job is not doubled
    assert again.status_code == 202
    async with engine.connect() as conn:
        n = (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'make_playback' AND asset_id = :i AND status IN ('queued', 'running')"),
                                {"i": pw["ready"]})).scalar_one()
    assert n == 1


async def test_reprocess_refuses_unknown_work(client, users, pw):
    h = H(users, "root")
    sel = {"asset_ids": [pw["ready"]]}
    assert (await client.post("/jobs/reprocess", headers=h, json={"job_type": "nonsense", "selection": sel})).status_code == 422
    assert (await client.post("/jobs/reprocess", headers=h, json={"job_type": "make_playback", "selection": {"asset_ids": [999999999]}})).status_code == 404
