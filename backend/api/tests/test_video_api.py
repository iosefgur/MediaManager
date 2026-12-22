"""Videos through the API: stream links, `streamVideo` (Range, HEAD, 416), the image rules, details,
scan counts, bulk places and the clean-up (docs/architecture.md, "Videos"). Synthetic data only.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
from datetime import datetime

import pytest
from PIL import Image
from sqlalchemy import text

from backend.api.tests.test_assets import asset, folder
from backend.api.tests.video_world import video_asset
from backend.core.previews import preview_path
from backend.core.runner import clean_history
from backend.core.video import RedactStreamTokens, redact_stream_tokens

DATA = bytes(range(256)) * 12  # 3072 bytes: every byte tells where it is
PATTERN = re.compile(r"^/api/v1/stream/[A-Za-z0-9_-]{43}/[^/]+$")
KEYS = ["clip", "twin", "same", "gone", "hidden", "image", "bad", "va", "vb", "vc", "vn", "i1", "gps"]


def H(users, name):
    return users[name][1]


@pytest.fixture(scope="module")
async def vw(engine, settings, users, app):
    """Videos with real files in the first source, an image, a hidden video, and a scan history."""
    ids: dict[str, int] = {}
    hashes: dict[str, bytes] = {}
    base = settings.library_root / "VideoApi"
    base.mkdir(parents=True, exist_ok=True)
    (base / "clip.mp4").write_bytes(DATA)
    (base / "twin_a.mp4").write_bytes(b"x" * 100)  # wrong size on disk (the database says 3072)
    (base / "twin_b.mp4").write_bytes(DATA)
    (base / "gone.mp4").unlink(missing_ok=True)
    (base / "hidden.mp4").write_bytes(DATA)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))
        await conn.execute(text("DELETE FROM scan_runs"))
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        top = await folder(conn, root, "VideoApi")
        orig = await folder(conn, top, "[Originals]")
        ids.update(top=top, orig=orig)
        when = datetime(2013, 3, 3, 10, 0)
        ids["clip"], hashes["clip"] = await video_asset(conn, top, "clip.mp4", when, size=len(DATA))
        ids["twin"], hashes["twin"] = await video_asset(conn, top, "twin_a.mp4", when, size=len(DATA))
        await conn.execute(
            text("INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
                 " SELECT :a, id, relative_path, 'twin_b.mp4', :s, 1 FROM folders WHERE id = :f"),
            {"a": ids["twin"], "f": top, "s": len(DATA)})
        ids["same"], hashes["same"] = await video_asset(conn, top, "same.mp4", when, size=len(DATA))  # no file on disk
        ids["gone"], hashes["gone"] = await video_asset(conn, top, "gone.mp4", when, size=len(DATA), status="missing")
        ids["hidden"], hashes["hidden"] = await video_asset(conn, orig, "hidden.mp4", when, size=len(DATA))
        ids["image"], _ = await asset(conn, top, "pic.jpg", when)
        ids["bad"], hashes["bad"] = await video_asset(conn, top, "bad.mp4", when, size=len(DATA))
        await conn.execute(text("UPDATE assets SET read_error = 'corrupt_video' WHERE id = :i"), {"i": ids["bad"]})
        ids["gps"], _ = await video_asset(conn, top, "gps.mp4", when, orientation=6)
        await conn.execute(text("INSERT INTO asset_locations (asset_id, source, lat, lon, status)"
                                " VALUES (:a, 'video_gps', 10, 20, 'auto')"), {"a": ids["gps"]})
        # scans: S1 added i1 + va; S2 added vn, changed vc (took the place of va)
        for key in ("i1",):
            ids[key], _ = await asset(conn, top, f"{key}.jpg", when)
        for key in ("va", "vb", "vc", "vn"):
            ids[key], _ = await video_asset(conn, top, f"{key}.mp4", when)

        async def run():
            return (await conn.execute(text("INSERT INTO scan_runs (status, photos_recorded) VALUES ('running', true)"
                                            " RETURNING id"))).scalar_one()

        async def record(scan, key, kind):
            await conn.execute(text("INSERT INTO scan_assets VALUES (:s, :a, :k)"), {"s": scan, "a": ids[key], "k": kind})

        async def finish(scan):
            await conn.execute(text("UPDATE scan_runs SET status = 'completed', finished_at = now() WHERE id = :i"), {"i": scan})

        s1 = await run()
        await record(s1, "i1", "added")
        await record(s1, "va", "added")
        await finish(s1)
        s2 = await run()
        await conn.execute(text("SET LOCAL session_replication_role = replica"))
        await conn.execute(text("UPDATE assets SET replaces_id = :r WHERE id = :c"), {"r": ids["va"], "c": ids["vc"]})
        await conn.execute(text("SET LOCAL session_replication_role = origin"))
        await record(s2, "vn", "added")
        await record(s2, "vc", "changed")
        await finish(s2)
        ids.update(s1=s1, s2=s2)
    await app.state.status.refresh()  # the folder of the source exists now
    for key in ("clip", "twin", "bad"):
        for variant in ("preview", "thumb"):
            path = preview_path(settings.data_dir, hashes[key], variant)
            path.parent.mkdir(parents=True, exist_ok=True)
            out = io.BytesIO()
            Image.new("RGB", (64, 36), "navy").save(out, "WEBP")
            path.write_bytes(out.getvalue())
    ids["_hashes"] = hashes  # type: ignore[assignment]
    yield ids
    names = [ids[k] for k in KEYS]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs"))
        await conn.execute(text("DELETE FROM scan_runs"))
        await conn.execute(text("UPDATE assets SET replaces_id = NULL WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": names})
        await conn.execute(text("DELETE FROM asset_files WHERE asset_id = ANY(CAST(:i AS bigint[]))"), {"i": names})
        await conn.execute(text("DELETE FROM assets WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": names})
        await conn.execute(text("DELETE FROM folders WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": [ids["orig"], ids["top"]]})


async def link(client, users, vw, key, user="ann", headers=None):
    r = await client.post(f"/assets/{vw[key]}/stream-link", headers=headers or H(users, user))
    assert r.status_code == 201, r.text
    return r.json()


def path_of(j) -> str:
    return j["url_path"].removeprefix("/api/v1")


# ---------------------------------------------------------------- createStreamLink

async def test_link_for_a_video(client, users, engine, vw):
    j = await link(client, users, vw, "clip")
    assert PATTERN.match(j["url_path"]) and j["url_path"].endswith("/clip.mp4")
    assert set(j) == {"url_path", "expires_at"}
    token = j["url_path"].split("/")[4]
    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT token_hash, asset_id, expires_at - created_at AS span,"
                                       " session_id FROM stream_links"))).all()
    mine = [r for r in row if bytes(r.token_hash) == hashlib.sha256(token.encode()).digest()]
    assert len(mine) == 1 and mine[0].asset_id == vw["clip"] and mine[0].span.total_seconds() == 6 * 3600
    assert all(token not in bytes(r.token_hash).hex() for r in row)  # only the hash is stored
    again = await link(client, users, vw, "clip")
    assert again["url_path"] != j["url_path"]  # each call makes a new link


async def test_link_for_an_admin_and_every_member(client, users, vw):
    for who in ("root", "ann", "bob"):  # not cy: test_accounts.py ends cy's session
        await link(client, users, vw, "clip", who)


async def test_link_errors(client, users, vw):
    h = H(users, "ann")
    r = await client.post(f"/assets/{vw['image']}/stream-link", headers=h)
    assert (r.status_code, r.json()["code"]) == (409, "not_a_video")
    r = await client.post(f"/assets/{vw['hidden']}/stream-link", headers=h)
    assert (r.status_code, r.json()["code"]) == (404, "not_found")
    r = await client.post(f"/assets/{vw['hidden']}/stream-link", headers=H(users, "root"))
    assert r.status_code == 404  # hidden for everyone
    r = await client.post("/assets/999999999/stream-link", headers=h)
    assert r.status_code == 404
    r = await client.post(f"/assets/{vw['gone']}/stream-link", headers=h)
    assert (r.status_code, r.json()["code"]) == (409, "file_missing")
    r = await client.post(f"/assets/{vw['clip']}/stream-link")
    assert r.status_code == 401


async def test_file_name_is_percent_encoded(client, users, engine, vw):
    async with engine.begin() as conn:
        aid, _ = await video_asset(conn, vw["top"], "חוף ים #1.mp4", size=len(DATA))
    try:
        j = await link(client, users, {"x": aid}, "x")
        assert PATTERN.match(j["url_path"]) and j["url_path"].endswith("%D7%97%D7%95%D7%A3%20%D7%99%D7%9D%20%231.mp4")
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM asset_files WHERE asset_id = :a"), {"a": aid})
            await conn.execute(text("DELETE FROM assets WHERE id = :a"), {"a": aid})


# ---------------------------------------------------------------- streamVideo

async def test_whole_file_without_any_authorization(client, users, vw):
    p = path_of(await link(client, users, vw, "clip"))
    r = await client.get(p)  # a player sends no Authorization header
    assert r.status_code == 200 and r.content == DATA
    assert r.headers["accept-ranges"] == "bytes"
    assert r.headers["etag"] == '"' + vw["_hashes"]["clip"].hex() + '"'
    assert r.headers["content-type"] == "video/mp4" and r.headers["content-length"] == str(len(DATA))
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers["content-disposition"].startswith('inline; filename="clip.mp4"')
    ignored = await client.get(p, headers={"Authorization": "Bearer nonsense"})
    assert ignored.status_code == 200  # the header is ignored here
    other_name = await client.get(p.rsplit("/", 1)[0] + "/anything.bin")
    assert other_name.status_code == 200 and other_name.content == DATA  # the name is ignored


@pytest.mark.parametrize(
    "header, first, last",
    [("bytes=0-9", 0, 9), ("bytes=100-199", 100, 199), ("bytes=3000-", 3000, 3071), ("bytes=-10", 3062, 3071),
     ("bytes=3070-5000", 3070, 3071), ("bytes=0-0", 0, 0), ("bytes=-5000", 0, 3071), ("bytes=3071-3071", 3071, 3071)],
)
async def test_single_ranges(client, users, vw, header, first, last):
    p = path_of(await link(client, users, vw, "clip"))
    r = await client.get(p, headers={"Range": header})
    assert r.status_code == 206, header
    assert r.headers["content-range"] == f"bytes {first}-{last}/{len(DATA)}"
    assert r.content == DATA[first:last + 1] and r.headers["content-length"] == str(last - first + 1)
    assert r.headers["accept-ranges"] == "bytes" and r.headers["etag"]


@pytest.mark.parametrize("header", ["bytes=0-4,10-14", "bytes=5-1", "bytes=", "items=0-5", "bytes=a-b", "garbage"])
async def test_several_or_odd_ranges_give_the_whole_file(client, users, vw, header):
    p = path_of(await link(client, users, vw, "clip"))
    r = await client.get(p, headers={"Range": header})
    assert (r.status_code, r.content) == (200, DATA), header


@pytest.mark.parametrize("header", ["bytes=3072-", "bytes=3072-4000", "bytes=99999-", "bytes=-0"])
async def test_range_past_the_end_is_416(client, users, vw, header):
    p = path_of(await link(client, users, vw, "clip"))
    r = await client.get(p, headers={"Range": header})
    assert r.status_code == 416 and r.json()["code"] == "range_not_satisfiable", header
    assert r.headers["content-range"] == f"bytes */{len(DATA)}"


async def test_if_range(client, users, vw):
    p = path_of(await link(client, users, vw, "clip"))
    etag = '"' + vw["_hashes"]["clip"].hex() + '"'
    same = await client.get(p, headers={"Range": "bytes=0-9", "If-Range": etag})
    assert (same.status_code, same.content) == (206, DATA[:10])
    other = await client.get(p, headers={"Range": "bytes=0-9", "If-Range": '"someone-else"'})
    assert (other.status_code, other.content) == (200, DATA)
    date = await client.get(p, headers={"Range": "bytes=0-9", "If-Range": "Wed, 21 Oct 2015 07:28:00 GMT"})
    assert (date.status_code, date.content) == (200, DATA)


async def test_head_has_the_headers_and_no_body(client, users, vw):
    p = path_of(await link(client, users, vw, "clip"))
    r = await client.head(p)
    assert r.status_code == 200 and r.content == b""
    assert r.headers["content-length"] == str(len(DATA)) and r.headers["accept-ranges"] == "bytes"
    assert r.headers["etag"] and r.headers["content-type"] == "video/mp4"
    r = await client.head(p, headers={"Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == b"" and r.headers["content-range"] == f"bytes 10-19/{len(DATA)}"
    assert r.headers["content-length"] == "10"
    r = await client.head(p, headers={"Range": "bytes=9999-"})
    assert r.status_code == 416


async def test_bad_links(client, users, engine, vw):
    p = path_of(await link(client, users, vw, "clip"))
    token = p.split("/")[2]
    for bad in (f"/stream/{'A' * 43}/x.mp4", "/stream/short/x.mp4", f"/stream/{token[:-1]}_/x.mp4",
                f"/stream/{token}!/x.mp4"):
        r = await client.get(bad)
        assert (r.status_code, r.json()["code"]) == (401, "unauthenticated"), bad
    async with engine.begin() as conn:  # an expired link
        await conn.execute(text("UPDATE stream_links SET created_at = now() - interval '7 hours',"
                                " expires_at = now() - interval '1 hour' WHERE token_hash = :h"),
                           {"h": hashlib.sha256(token.encode()).digest()})
    r = await client.get(p)
    assert (r.status_code, r.json()["code"]) == (401, "unauthenticated")


async def test_a_video_that_became_hidden_is_404(client, users, engine, vw):
    async with engine.begin() as conn:  # visible first, then hidden by moving its only file
        aid, _ = await video_asset(conn, vw["top"], "soon_hidden.mp4", size=len(DATA))
    try:
        p = path_of(await link(client, users, {"x": aid}, "x"))
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE asset_files SET folder_id = :o, folder_path = 'VideoApi/[Originals]'"
                                    " WHERE asset_id = :a"), {"o": vw["orig"], "a": aid})
        r = await client.get(p)
        assert (r.status_code, r.json()["code"]) == (404, "not_found")
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM asset_files WHERE asset_id = :a"), {"a": aid})
            await conn.execute(text("DELETE FROM assets WHERE id = :a"), {"a": aid})


async def test_the_link_dies_with_its_session(client, users, engine, vw):
    login = await client.post("/auth/login", json={"username": "bob", "password": "correct horse battery",
                                                   "client_name": "t"})
    mine = {"Authorization": f"Bearer {login.json()['token']}"}
    p = path_of(await link(client, users, vw, "clip", headers=mine))
    assert (await client.get(p)).status_code == 200
    out = await client.post("/auth/logout", headers=mine)
    assert out.status_code == 204
    r = await client.get(p)
    assert (r.status_code, r.json()["code"]) == (401, "unauthenticated")
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM stream_links WHERE session_id NOT IN"
                                        " (SELECT id FROM sessions)"))).scalar_one() == 0


async def test_the_link_dies_when_the_session_expires_or_the_user_is_disabled(client, users, engine, vw):
    login = await client.post("/auth/login", json={"username": "bob", "password": "correct horse battery",
                                                   "client_name": "t"})
    token = login.json()["token"]
    mine = {"Authorization": f"Bearer {token}"}
    p = path_of(await link(client, users, vw, "clip", headers=mine))
    from backend.core.security import token_digest

    async with engine.begin() as conn:
        await conn.execute(text("UPDATE sessions SET created_at = now() - interval '2 hours', last_used_at = now() - interval '2 hours',"
                                " expires_at = now() - interval '1 minute' WHERE token_hash = :h"),
                           {"h": token_digest(token)})
    assert (await client.get(p)).status_code == 401
    p = path_of(await link(client, users, vw, "clip", "bob"))
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE users SET is_active = false WHERE id = :u"), {"u": users["bob"][0]})
    try:
        assert (await client.get(p)).status_code == 401
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE users SET is_active = true WHERE id = :u"), {"u": users["bob"][0]})
    assert (await client.get(p)).status_code == 200  # active again: the same link works


async def test_streaming_does_not_touch_the_session(client, users, engine, vw):
    p = path_of(await link(client, users, vw, "clip"))
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE sessions SET last_used_at = now() - interval '2 days' WHERE user_id = :u"),
                           {"u": users["ann"][0]})
    async with engine.connect() as conn:
        before = (await conn.execute(text("SELECT id, last_used_at, expires_at FROM sessions ORDER BY id"))).all()
    assert (await client.get(p)).status_code == 200
    assert (await client.get(p, headers={"Range": "bytes=1-2"})).status_code == 206
    async with engine.connect() as conn:
        after = (await conn.execute(text("SELECT id, last_used_at, expires_at FROM sessions ORDER BY id"))).all()
    assert before == after
    async with engine.begin() as conn:  # put the session back for the other tests
        await conn.execute(text("UPDATE sessions SET last_used_at = now() WHERE user_id = :u"), {"u": users["ann"][0]})


async def test_file_choice_skips_a_copy_of_the_wrong_size(client, users, vw):
    p = path_of(await link(client, users, vw, "twin"))  # twin_a.mp4 is 100 bytes on disk, twin_b.mp4 is right
    r = await client.get(p)
    assert (r.status_code, r.content) == (200, DATA)


async def test_no_readable_copy_is_file_missing(client, users, vw):
    p = path_of(await link(client, users, vw, "same"))  # the file is not on disk
    r = await client.get(p)
    assert (r.status_code, r.json()["code"]) == (404, "file_missing")


async def test_unavailable_source_is_library_unavailable(client, users, app, engine, vw):
    p = path_of(await link(client, users, vw, "clip"))
    async with engine.connect() as conn:
        sid = (await conn.execute(text("SELECT source_id FROM asset_files WHERE asset_id = :a"),
                                  {"a": vw["clip"]})).scalar_one()
    status = app.state.status
    await status.refresh(only_new=True)
    old = status._available.get(sid)
    status._available[sid] = False
    try:
        r = await client.get(p)
        assert (r.status_code, r.json()["code"]) == (409, "library_unavailable")
    finally:
        status._available[sid] = True if old is None else old
    assert (await client.get(p)).status_code == 200


async def test_the_token_is_not_logged(client, users, vw, caplog):
    j = await link(client, users, vw, "clip")
    token = j["url_path"].split("/")[4]
    with caplog.at_level(logging.DEBUG):
        await client.get(path_of(j))
        await client.get(path_of(j), headers={"Range": "bytes=9999-"})
        await client.get(f"/stream/{token}x/clip.mp4")
    server = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "httpcore")))
    assert token not in server


def test_redaction_of_stream_urls():
    token = "A" * 43
    assert redact_stream_tokens(f'GET /api/v1/stream/{token}/clip%20a.mp4 HTTP/1.1') == \
        "GET /api/v1/stream/***/clip%20a.mp4 HTTP/1.1"
    assert redact_stream_tokens("GET /api/v1/assets/5/image") == "GET /api/v1/assets/5/image"
    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s"', ("1.2.3.4", "GET", f"/api/v1/stream/{token}/x.mp4"), None)
    assert RedactStreamTokens().filter(rec) and token not in rec.getMessage() and "/stream/***/x.mp4" in rec.getMessage()


async def test_expired_links_are_cleaned_up_daily(client, users, engine, vw):
    j = await link(client, users, vw, "clip")
    token = j["url_path"].split("/")[4]
    digest = hashlib.sha256(token.encode()).digest()
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE stream_links SET created_at = now() - interval '9 hours',"
                                " expires_at = now() - interval '3 hours' WHERE token_hash = :h"), {"h": digest})
    await clean_history(engine)
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM stream_links WHERE token_hash = :h"),
                                   {"h": digest})).scalar_one() == 0
        assert (await conn.execute(text("SELECT count(*) FROM stream_links WHERE expires_at < now()"))).scalar_one() == 0


# ---------------------------------------------------------------- images and details

async def test_thumb_and_preview_of_a_video(client, users, vw):
    h = H(users, "ann")
    for variant in ("thumb", "preview"):
        r = await client.get(f"/assets/{vw['clip']}/image", headers=h, params={"variant": variant})
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
        assert "x-image-variant" not in r.headers


@pytest.mark.parametrize("variant", ["screen", "full"])
async def test_screen_and_full_of_a_video_are_the_preview(client, users, vw, variant):
    h = H(users, "ann")
    preview = await client.get(f"/assets/{vw['clip']}/image", headers=h, params={"variant": "preview"})
    r = await client.get(f"/assets/{vw['clip']}/image", headers=h, params={"variant": variant})
    assert r.status_code == 200 and r.content == preview.content and r.headers["content-type"] == "image/webp"
    assert r.headers["x-image-variant"] == "preview"
    pinned = await client.get(f"/assets/{vw['clip']}/image", headers=h, params={"variant": variant, "edit_version": 0})
    assert pinned.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert pinned.headers["x-image-variant"] == "preview"
    etag = r.headers["etag"]
    again = await client.get(f"/assets/{vw['clip']}/image", headers={**h, "If-None-Match": etag}, params={"variant": variant})
    assert again.status_code == 304


async def test_corrupt_video_has_no_image_but_original_still_works(client, users, vw):
    h = H(users, "ann")
    for variant in ("thumb", "preview", "full", "screen"):
        r = await client.get(f"/assets/{vw['bad']}/image", headers=h, params={"variant": variant})
        assert (r.status_code, r.json()["code"]) == (404, "image_unreadable"), variant
    items = (await client.post("/assets/query", headers=h, json={"filter": {"unreadable": True}, "limit": 50})).json()["items"]
    assert [(i["id"], i["read_error"]) for i in items if i["id"] == vw["bad"]] == [(vw["bad"], "corrupt_video")]


async def test_original_of_a_video_is_the_file(client, users, vw):
    r = await client.get(f"/assets/{vw['clip']}/image", headers=H(users, "ann"), params={"variant": "original"})
    assert r.status_code == 200 and r.content == DATA and r.headers["content-type"] == "video/mp4"


async def test_detail_of_a_video_and_of_an_image(client, users, vw):
    h = H(users, "ann")
    d = (await client.get(f"/assets/{vw['gps']}", headers=h)).json()
    assert d["asset_type"] == "video" and d["duration_ms"] == 42_000
    assert d["video"] == {"duration_ms": 42_000, "video_codec": "h264", "audio_codec": "aac", "rotation": 90}
    assert d["faces"] == [] and d["taken_source"] == "video_tags"
    assert d["location"]["source"] == "video_gps" and d["location"]["lat"] == 10
    for key, rotation in (("clip", 0),):
        got = (await client.get(f"/assets/{vw[key]}", headers=h)).json()
        assert got["video"]["rotation"] == rotation
    img = (await client.get(f"/assets/{vw['image']}", headers=h)).json()
    assert img["video"] is None and img["asset_type"] == "image" and img["duration_ms"] is None


@pytest.mark.parametrize("orientation, rotation", [(1, 0), (6, 90), (3, 180), (8, 270)])
async def test_rotation_from_orientation(client, users, engine, vw, orientation, rotation):
    async with engine.begin() as conn:
        aid, _ = await video_asset(conn, vw["top"], f"rot{orientation}.mp4", orientation=orientation)
    try:
        d = (await client.get(f"/assets/{aid}", headers=H(users, "ann"))).json()
        assert d["video"]["rotation"] == rotation
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM asset_files WHERE asset_id = :a"), {"a": aid})
            await conn.execute(text("DELETE FROM assets WHERE id = :a"), {"a": aid})


async def test_selection_with_only_media_kind_all_is_not_a_condition(client, users, vw):
    r = await client.post("/assets/bulk-location", headers=H(users, "ann"), json={
        "selection": {"filter": {"media_kind": "all"}}, "location": {"type": "unknown"}, "dry_run": True})
    assert r.status_code == 422
    r = await client.post("/assets/bulk-location", headers=H(users, "ann"), json={
        "selection": {"filter": {"media_kind": "video", "folder_id": vw["top"]}}, "location": {"type": "unknown"},
        "dry_run": True})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- bulk places

async def _locs(engine, aid):
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT source, status, batch_id FROM asset_locations WHERE asset_id = :a"
                                        " ORDER BY id"), {"a": aid})).all()


async def test_bulk_location_treats_video_gps_as_gps(client, users, engine, vw):
    h = H(users, "ann")
    gps, plain = vw["gps"], vw["clip"]
    where = {"type": "point", "lat": 50, "lon": 51}
    dry = await client.post("/assets/bulk-location", headers=h, json={
        "selection": {"asset_ids": [gps, plain]}, "location": where, "dry_run": True})
    assert dry.json() == {"matched": 2, "changed": 1, "skipped": 1, "change_id": None}  # the GPS one is skipped
    res = (await client.post("/assets/bulk-location", headers=h, json={
        "selection": {"asset_ids": [gps, plain]}, "location": where, "replace_gps": True})).json()
    assert (res["changed"], res["skipped"]) == (2, 0)
    assert sorted((x.source, x.status) for x in await _locs(engine, gps)) == [("human", "confirmed"), ("video_gps", "rejected")]
    out = await client.post(f"/changes/{res['change_id']}/undo", headers=h)
    assert out.status_code == 200, out.text
    assert sorted((x.source, x.status) for x in await _locs(engine, gps)) == [("human", "retracted"), ("video_gps", "auto")]
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT lat FROM assets WHERE id = :a"), {"a": gps})).scalar_one() == 10
    unknown = (await client.post("/assets/bulk-location", headers=h, json={
        "selection": {"asset_ids": [gps, plain]}, "location": {"type": "unknown"}})).json()
    assert (unknown["changed"], unknown["skipped"]) == (1, 1)  # only a GPS position can be wrong
    assert (await _locs(engine, gps))[0].status == "rejected"
    await client.post(f"/changes/{unknown['change_id']}/undo", headers=h)
    assert (await _locs(engine, gps))[0].status == "auto"


# ---------------------------------------------------------------- scans

async def test_scan_report_counts_videos(client, users, vw):
    r = (await client.get("/scans/report", headers=H(users, "bob"), params={"after": 0})).json()
    assert (r["photos_added"], r["photos_changed"], r["videos_added"], r["videos_changed"]) == (3, 1, 2, 1)
    assert [(s["photos_added"], s["photos_changed"], s["videos_added"], s["videos_changed"])
            for s in r["by_source"]] == [(3, 1, 2, 1)]
    only_s2 = (await client.get("/scans/report", headers=H(users, "bob"), params={"after": vw["s1"]})).json()
    assert (only_s2["photos_added"], only_s2["photos_changed"], only_s2["videos_added"], only_s2["videos_changed"]) == (1, 1, 1, 1)
    default = (await client.get("/scans/report", headers=H(users, "bob"))).json()  # the newest scan alone
    assert (default["photos_added"], default["videos_added"]) == (1, 1)


async def test_list_scans_counts_videos(client, users, vw):
    items = (await client.get("/scans", headers=H(users, "root"))).json()["items"]
    got = {s["id"]: (s["photos_added"], s["photos_changed"], s["videos_added"], s["videos_changed"]) for s in items}
    assert got[vw["s1"]] == (2, 0, 1, 0)
    assert got[vw["s2"]] == (1, 1, 1, 1)


@pytest.mark.parametrize(
    "extra, want",
    [({}, ["i1", "va", "vc", "vn"]), ({"media_kind": "video"}, ["va", "vc", "vn"]), ({"media_kind": "image"}, ["i1"])],
)
async def test_found_by_scans_with_media_kind(client, users, vw, extra, want):
    r = await client.post("/assets/query", headers=H(users, "ann"), json={
        "filter": {"found_by_scans": {"after": 0, "through": vw["s2"]}, **extra}, "limit": 100})
    back = {vw[k]: k for k in ("i1", "va", "vb", "vc", "vn")}
    assert sorted(back[i["id"]] for i in r.json()["items"]) == want


# ---------------------------------------------------------------- status

async def test_status_tells_whether_the_video_tools_work(client, users, app):
    s = (await client.get("/status", headers=H(users, "ann"))).json()
    assert s["video_tools_available"] is app.state.status.video_tools_available
    old = app.state.status.video_tools_available
    try:
        app.state.status.video_tools_available = not old
        s = (await client.get("/status", headers=H(users, "ann"))).json()
        assert s["video_tools_available"] is (not old)
    finally:
        app.state.status.video_tools_available = old


async def test_require_image_refuses_a_video(engine, vw):
    from backend.api.common import require_image
    from backend.api.errors import ApiError

    async with engine.connect() as conn:
        await require_image(conn, vw["image"])
        await require_image(conn, 999_999_999)  # unknown: the caller answers 404
        with pytest.raises(ApiError) as caught:
            await require_image(conn, vw["clip"])
    assert (caught.value.status, caught.value.code) == (409, "not_an_image")
