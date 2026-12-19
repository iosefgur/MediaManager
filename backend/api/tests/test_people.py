"""People, faces and groups (docs/openapi.yaml, People). Synthetic data only."""

import pytest
from sqlalchemy import text

from backend.api.tests.aihelp import (
    FACE_MODEL,
    make_asset,
    make_cluster,
    make_face,
    make_model,
    make_person,
    unit,
    wipe,
)

pytestmark = pytest.mark.usefixtures("clean")


@pytest.fixture
async def clean(engine):
    await wipe(engine)
    yield
    await wipe(engine)


def H(users, name):
    return users[name][1]


async def jobs(engine, job_type="suggest_people"):
    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT dedupe_key, payload FROM jobs WHERE job_type = :t ORDER BY dedupe_key"), {"t": job_type})
        return [(r.dedupe_key, r.payload) for r in rows]


async def test_person_crud_counts_cover_and_delete(client, users, engine):
    ann, bob = H(users, "ann"), H(users, "bob")
    fm = await make_model(engine, "face", FACE_MODEL)
    r = await client.post("/people", headers=ann, json={"name": "  Dana  "})
    assert r.status_code == 201
    p = r.json()
    assert p["name"] == "Dana" and p["confirmed_count"] == 0 and p["cover_face_id"] is None
    assert (await client.post("/people", headers=ann, json={"name": "  "})).status_code == 422
    twin = (await client.post("/people", headers=bob, json={"name": "Dana"})).json()  # names may repeat
    a1, a2, hidden = [await make_asset(engine, n) for n in ("a1.jpg", "a2.jpg")] + [await make_asset(engine, "h.jpg", in_originals=True)]
    f1 = await make_face(engine, a1, fm, unit(512, (0, 1.0)), score=0.7, person=p["id"], status="confirmed", user_id=users["ann"][0])
    f2 = await make_face(engine, a2, fm, unit(512, (0, 1.0)), score=0.95, person=p["id"], status="confirmed", user_id=users["ann"][0])
    await make_face(engine, hidden, fm, unit(512, (0, 1.0)), person=p["id"], status="confirmed", user_id=users["ann"][0])
    await make_face(engine, a1, fm, unit(512, (1, 1.0)), person=p["id"], status="suggested", match=0.6)
    got = (await client.get(f"/people/{p['id']}", headers=bob)).json()
    assert (got["confirmed_count"], got["suggested_count"], got["cover_face_id"]) == (2, 1, f2)
    # cover: only a face confirmed as this person
    bad = await client.patch(f"/people/{p['id']}", headers=ann, json={"revision": got["revision"], "cover_face_id": 999999})
    assert bad.status_code == 422
    r = await client.patch(f"/people/{p['id']}", headers=ann, json={"revision": got["revision"], "cover_face_id": f1, "name": "Dana K"})
    assert r.status_code == 200 and r.json()["cover_face_id"] == f1 and r.json()["name"] == "Dana K"
    stale = await client.patch(f"/people/{p['id']}", headers=ann, json={"revision": got["revision"], "name": "x"})
    assert (stale.status_code, stale.json()["code"]) == (409, "revision_conflict")
    assert (await client.patch(f"/people/{p['id']}", headers=ann, json={"revision": r.json()["revision"], "name": None})).status_code == 422
    listed = (await client.get("/people", headers=bob)).json()["items"]
    assert [x["name"] for x in listed] == ["Dana", "Dana K"]
    # delete: refused while a confirmed face refers to the person
    d = await client.delete(f"/people/{p['id']}", headers=ann, params={"revision": r.json()["revision"]})
    assert (d.status_code, d.json()["code"]) == (409, "person_in_use")
    assert (await client.delete(f"/people/{twin['id']}", headers=ann, params={"revision": 99})).status_code == 409
    # a person with suggestions only can go; the suggestions and rejections go with them
    sug = await make_face(engine, a2, fm, unit(512, (2, 1.0)), person=twin["id"], status="suggested", match=0.7)
    other = await make_face(engine, a1, fm, unit(512, (3, 1.0)))
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO face_rejections (face_id, person_id, decided_by) VALUES (:f, :p, :u)"),
                           {"f": other, "p": twin["id"], "u": users["ann"][0]})
    assert (await client.delete(f"/people/{twin['id']}", headers=ann, params={"revision": twin["revision"]})).status_code == 204
    assert (await client.get(f"/people/{twin['id']}", headers=ann)).status_code == 404
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT person_status, person_id FROM faces WHERE id = :i"), {"i": sug})).one() == ("none", None)
        assert (await conn.execute(text("SELECT count(*) FROM face_rejections"))).scalar_one() == 0
    assert (await client.get("/people/999999", headers=ann)).status_code == 404


async def test_decide_faces_all_actions_and_follow_up(client, users, engine):
    ann = H(users, "ann")
    fm = await make_model(engine, "face", FACE_MODEL)
    pa = await make_person(engine, "A", users["ann"][0])
    pb = await make_person(engine, "B", users["ann"][0])
    a1, a2 = await make_asset(engine, "a1.jpg"), await make_asset(engine, "a2.jpg")
    f1 = await make_face(engine, a1, fm, unit(512, (0, 1.0)))
    f2 = await make_face(engine, a2, fm, unit(512, (1, 1.0)), person=pb, status="suggested", match=0.8)
    f3 = await make_face(engine, a2, fm, unit(512, (2, 1.0)))
    f4 = await make_face(engine, a2, fm, unit(512, (3, 1.0)))
    revisions = {}
    for a in (a1, a2):
        for x in (await client.get("/faces", headers=ann, params={"asset_id": a})).json()["items"]:
            revisions[x["id"]] = x["revision"]
    rev = lambda fid, _aid: revisions[fid]  # noqa: E731
    r = await client.post("/faces/decisions", headers=ann, json={"decisions": [
        {"face_id": f1, "revision": rev(f1, a1), "action": "confirm", "person_id": pa},
        {"face_id": f2, "revision": rev(f2, a2), "action": "reject", "person_id": pb},
        {"face_id": f3, "revision": rev(f3, a2), "action": "ignore"},
        {"face_id": f4, "revision": 99, "action": "not_a_face"},
        {"face_id": 999999, "revision": 1, "action": "ignore"},
        {"face_id": f4, "revision": rev(f4, a2), "action": "confirm", "person_id": 999999},
    ]})
    assert r.status_code == 200
    res = r.json()["results"]
    assert [x["result"] for x in res] == ["applied", "applied", "applied", "revision_conflict", "not_found", "not_found"]
    first = res[0]["face"]
    assert (first["person_id"], first["person_status"], first["person_name"], first["decided_by"], first["match_score"]) == (pa, "confirmed", "A", users["ann"][0], None)
    assert first["revision"] > 1
    assert res[1]["face"]["person_status"] == "none" and res[1]["face"]["person_id"] is None
    assert res[2]["face"]["person_status"] == "ignored" and res[3]["face"]["revision"] == 1
    assert await jobs(engine) == [(f"asset:{a2}", {}), (f"person:{pa}", {"person_id": pa})]
    async with engine.connect() as conn:  # the rejection is remembered
        assert (await conn.execute(text("SELECT count(*) FROM face_rejections WHERE face_id = :f AND person_id = :p"), {"f": f2, "p": pb})).scalar_one() == 1
    # a confirmation can be replaced, and clear removes the decision (the rejection stays)
    cur = res[0]["face"]["revision"]
    r = await client.post("/faces/decisions", headers=ann, json={"decisions": [{"face_id": f1, "revision": cur, "action": "confirm", "person_id": pb}]})
    cur = r.json()["results"][0]["face"]["revision"]
    assert r.json()["results"][0]["face"]["person_id"] == pb
    r = await client.post("/faces/decisions", headers=ann, json={"decisions": [{"face_id": f1, "revision": cur, "action": "clear"}]})
    assert r.json()["results"][0]["face"]["person_status"] == "none"
    # rejecting the person a face is confirmed as also clears it
    cur = (await client.get("/faces", headers=ann, params={"asset_id": a2})).json()["items"]
    f3_now = next(x for x in cur if x["id"] == f3)
    r = await client.post("/faces/decisions", headers=ann, json={"decisions": [{"face_id": f3, "revision": f3_now["revision"], "action": "confirm", "person_id": pa}]})
    c = r.json()["results"][0]["face"]
    r = await client.post("/faces/decisions", headers=ann, json={"decisions": [{"face_id": f3, "revision": c["revision"], "action": "reject", "person_id": pa}]})
    assert r.json()["results"][0]["face"]["person_status"] == "none"
    # validation
    for bad in ({"action": "confirm"}, {"action": "clear", "person_id": pa}, {"action": "dance"}):
        r = await client.post("/faces/decisions", headers=ann, json={"decisions": [{"face_id": f1, "revision": 1, **bad}]})
        assert r.status_code == 422
    assert (await client.post("/faces/decisions", headers=ann, json={"decisions": []})).status_code == 422
    # merged people cannot be named
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE persons SET merged_into_id = :t WHERE id = :s"), {"t": pa, "s": pb})
    cur = (await client.get("/faces", headers=ann, params={"asset_id": a1})).json()["items"][0]
    r = await client.post("/faces/decisions", headers=ann, json={"decisions": [{"face_id": f1, "revision": cur["revision"], "action": "confirm", "person_id": pb}]})
    assert r.json()["results"][0]["result"] == "person_merged"


async def test_list_faces_conditions_order_and_paging(client, users, engine):
    ann = H(users, "ann")
    fm = await make_model(engine, "face", FACE_MODEL)
    old = await make_model(engine, "face", ("local", "old", "1"), active=False)
    p = await make_person(engine, "P", users["ann"][0])
    a1, a2 = await make_asset(engine, "a1.jpg"), await make_asset(engine, "a2.jpg")
    hidden = await make_asset(engine, "h.jpg", in_originals=True)
    c = await make_cluster(engine, fm)
    s1 = await make_face(engine, a1, fm, unit(512, (0, 1.0)), person=p, status="suggested", match=0.55)
    s2 = await make_face(engine, a2, fm, unit(512, (1, 1.0)), person=p, status="suggested", match=0.9)
    s3 = await make_face(engine, a2, fm, unit(512, (2, 1.0)), person=p, status="suggested", match=0.7)
    n1 = await make_face(engine, a1, fm, unit(512, (3, 1.0)), cluster=c)
    n2 = await make_face(engine, a2, fm, unit(512, (4, 1.0)))
    await make_face(engine, hidden, fm, unit(512, (5, 1.0)))
    await make_face(engine, a1, old, unit(512, (6, 1.0)))
    assert (await client.get("/faces", headers=ann)).status_code == 422
    assert (await client.get("/faces", headers=ann, params={"ungrouped": "false"})).status_code == 422
    ids = lambda r: [x["id"] for x in r.json()["items"]]  # noqa: E731
    r = await client.get("/faces", headers=ann, params={"status": "suggested"})
    assert ids(r) == [s2, s3, s1] and r.json()["items"][0]["match_score"] == pytest.approx(0.9)
    r = await client.get("/faces", headers=ann, params={"person_id": p, "status": "suggested", "limit": 2})
    assert ids(r) == [s2, s3] and r.json()["next_cursor"]
    r2 = await client.get("/faces", headers=ann, params={"person_id": p, "status": "suggested", "limit": 2, "cursor": r.json()["next_cursor"]})
    assert ids(r2) == [s1] and r2.json()["next_cursor"] is None
    assert (await client.get("/faces", headers=ann, params={"person_id": 1, "status": "suggested", "cursor": r.json()["next_cursor"]})).status_code == 422
    assert ids(await client.get("/faces", headers=ann, params={"status": "none", "ungrouped": "true"})) == [n2]
    assert ids(await client.get("/faces", headers=ann, params={"cluster_id": c})) == [n1]
    assert (await client.get("/faces", headers=ann, params={"cluster_id": c + 1000})).status_code == 404
    assert ids(await client.get("/faces", headers=ann, params={"asset_id": a2})) == [n2, s3, s2]  # newest first
    assert ids(await client.get("/faces", headers=ann, params={"asset_id": hidden})) == []
    # the photo detail lists the same faces
    detail = (await client.get(f"/assets/{a2}", headers=ann)).json()
    assert {f["id"] for f in detail["faces"]} >= {s2, s3, n2}


async def test_groups_list_and_decision(client, users, engine):
    ann, bob = H(users, "ann"), H(users, "bob")
    fm = await make_model(engine, "face", FACE_MODEL)
    p = await make_person(engine, "P", users["ann"][0])
    assets = [await make_asset(engine, f"g{i}.jpg") for i in range(5)]
    big, small, lone = await make_cluster(engine, fm), await make_cluster(engine, fm), await make_cluster(engine, fm)
    bf = [await make_face(engine, assets[i], fm, unit(512, (i, 1.0)), score=0.5 + i / 10, cluster=big) for i in range(4)]
    for i in range(2):
        await make_face(engine, assets[i], fm, unit(512, (10 + i, 1.0)), cluster=small)
    await make_face(engine, assets[0], fm, unit(512, (20, 1.0)), cluster=lone)
    # a decided face does not count
    await make_face(engine, assets[4], fm, unit(512, (21, 1.0)), cluster=small, status="ignored", user_id=users["ann"][0])
    r = (await client.get("/face-clusters", headers=bob)).json()
    assert [(g["id"], g["face_count"]) for g in r["items"]] == [(big, 4), (small, 2)]
    assert r["items"][0]["sample_face_ids"] == [bf[3], bf[2], bf[1], bf[0]]  # best detection first
    page = (await client.get("/face-clusters", headers=bob, params={"limit": 1})).json()
    assert [g["id"] for g in page["items"]] == [big] and page["next_cursor"]
    page2 = (await client.get("/face-clusters", headers=bob, params={"limit": 1, "cursor": page["next_cursor"]})).json()
    assert [g["id"] for g in page2["items"]] == [small] and page2["next_cursor"] is None
    # decide
    assert (await client.post(f"/face-clusters/{big}/decision", headers=ann, json={"action": "confirm"})).status_code == 422
    assert (await client.post("/face-clusters/999999/decision", headers=ann, json={"action": "ignore"})).status_code == 404
    assert (await client.post(f"/face-clusters/{big}/decision", headers=ann, json={"action": "confirm", "person_id": 999999})).status_code == 404
    async with engine.begin() as conn:  # a rejection for this person is respected
        await conn.execute(text("INSERT INTO face_rejections (face_id, person_id, decided_by) VALUES (:f, :p, :u)"), {"f": bf[0], "p": p, "u": users["ann"][0]})
    r = await client.post(f"/face-clusters/{big}/decision", headers=ann, json={"action": "confirm", "person_id": p, "exclude_face_ids": [bf[1]]})
    assert r.status_code == 200 and r.json() == {"matched": 4, "changed": 2, "skipped": 2, "change_id": None}
    assert await jobs(engine) == [(f"person:{p}", {"person_id": p})]
    me = (await client.get(f"/people/{p}", headers=ann)).json()
    assert me["confirmed_count"] == 2
    r = await client.post(f"/face-clusters/{small}/decision", headers=bob, json={"action": "ignore"})
    assert r.json()["changed"] == 2
    assert (await client.get("/face-clusters", headers=bob)).json()["items"] == [{"id": big, "face_count": 2, "photo_count": 2, "sample_face_ids": [bf[1], bf[0]], "suggestion": None}]


async def test_faces_on_photos_without_present_file_agree_with_photo_list(client, users, engine):
    ann = H(users, "ann")
    fm = await make_model(engine, "face", FACE_MODEL)
    p = await make_person(engine, "P", users["ann"][0])
    ok = [await make_asset(engine, f"v{i}.jpg") for i in range(2)]
    gone = await make_asset(engine, "gone.jpg")
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE asset_files SET status = 'missing', missing_since = now() WHERE asset_id = :a"), {"a": gone})
    c = await make_cluster(engine, fm)
    f_ok = [await make_face(engine, ok[i], fm, unit(512, (i, 1.0)), cluster=c) for i in range(2)]
    f_gone = await make_face(engine, gone, fm, unit(512, (5, 1.0)), cluster=c)
    sug = await make_face(engine, gone, fm, unit(512, (6, 1.0)), person=p, status="suggested")
    # the photo list does not know the photo ...
    r = await client.post("/assets/query", headers=ann, json={"filter": {"face_cluster_id": c}, "start": {"asset_id": gone}})
    assert r.status_code == 404
    # ... so the face lists, group counts and the person's counts must not know it either
    for params in ({"cluster_id": c}, {"asset_id": gone}, {"status": "suggested"}, {"person_id": p}, {"undecided": True}):
        got = [f["id"] for f in (await client.get("/faces", headers=ann, params=params)).json()["items"]]
        assert f_gone not in got and sug not in got, params
    got = [f["id"] for f in (await client.get("/faces", headers=ann, params={"cluster_id": c})).json()["items"]]
    assert sorted(got) == sorted(f_ok)
    g = (await client.get("/face-clusters", headers=ann)).json()["items"]
    assert [(x["face_count"], x["photo_count"], sorted(x["sample_face_ids"])) for x in g] == [(2, 2, sorted(f_ok))]
    me = (await client.get(f"/people/{p}", headers=ann)).json()
    assert me["suggested_count"] == 0


async def test_merge_is_admin_only_and_checked(client, users, engine):
    ann, root = H(users, "ann"), H(users, "root")
    fm = await make_model(engine, "face", FACE_MODEL)
    a = (await client.post("/people", headers=ann, json={"name": "A"})).json()
    b = (await client.post("/people", headers=ann, json={"name": "B"})).json()
    aid = await make_asset(engine, "a.jpg")
    await make_face(engine, aid, fm, unit(512, (0, 1.0)), person=a["id"], status="confirmed", user_id=users["ann"][0])
    body = {"revision": a["revision"], "into_person_id": b["id"], "into_revision": b["revision"]}
    assert (await client.post(f"/people/{a['id']}/merge", headers=ann, json=body)).status_code == 403
    assert (await client.post(f"/people/{a['id']}/merge", headers=root, json={**body, "into_person_id": a["id"]})).status_code == 422
    assert (await client.post(f"/people/{a['id']}/merge", headers=root, json={**body, "into_revision": 77})).status_code == 409
    assert (await client.post(f"/people/{a['id']}/merge", headers=root, json={**body, "into_person_id": 99999})).status_code == 404
    r = await client.post(f"/people/{a['id']}/merge", headers=root, json=body)
    assert r.status_code == 200 and r.json()["id"] == b["id"] and r.json()["confirmed_count"] == 1
    assert await jobs(engine) == [(f"person:{b['id']}", {"person_id": b["id"]})]
    assert [p["id"] for p in (await client.get("/people", headers=ann)).json()["items"]] == [b["id"]]
    assert (await client.get(f"/people/{a['id']}", headers=ann)).json()["id"] == b["id"]
    again = await client.post(f"/people/{a['id']}/merge", headers=root, json=body)
    assert (again.status_code, again.json()["code"]) == (409, "person_merged")
    assert (await client.patch(f"/people/{a['id']}", headers=ann, json={"revision": 1, "name": "z"})).json()["code"] == "person_merged"
    # a merged person cannot be deleted either
    assert (await client.delete(f"/people/{a['id']}", headers=ann, params={"revision": 2})).status_code == 409


async def test_face_image_crop_and_cache(client, users, engine, settings):

    ann = H(users, "ann")
    fm = await make_model(engine, "face", FACE_MODEL)
    aid = await make_asset(engine, "a.jpg", with_preview=(1600, 900), settings=settings)
    bare = await make_asset(engine, "b.jpg")
    f = await make_face(engine, aid, fm, unit(512, (0, 1.0)), box=(0.9, 0.8, 0.1, 0.2))
    fb = await make_face(engine, bare, fm, unit(512, (1, 1.0)))
    r = await client.get(f"/faces/{f}/image", headers=ann)
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    from io import BytesIO

    from PIL import Image

    img = Image.open(BytesIO(r.content))
    assert img.size == (256, 256)
    again = await client.get(f"/faces/{f}/image", headers={**ann, "If-None-Match": r.headers["etag"]})
    assert again.status_code == 304
    r = await client.get(f"/faces/{fb}/image", headers=ann)
    assert (r.status_code, r.json()["code"]) == (404, "preview_not_ready")
    assert (await client.get("/faces/999999/image", headers=ann)).status_code == 404


async def test_face_image_disk_cache(client, users, engine, settings, monkeypatch):
    import asyncio as aio
    import time

    from backend.api import people as people_mod

    ann = H(users, "ann")
    fm = await make_model(engine, "face", FACE_MODEL)
    aid = await make_asset(engine, "a.jpg", with_preview=(1600, 900), settings=settings)
    f = await make_face(engine, aid, fm, unit(512, (0, 1.0)), box=(0.4, 0.4, 0.1, 0.2))
    calls = []
    real = people_mod._crop

    def counting(data, box):
        calls.append(box)
        return real(data, box)

    monkeypatch.setattr(people_mod, "_crop", counting)
    before = set((settings.data_dir / "facecrops").rglob("*.webp"))
    first = await client.get(f"/faces/{f}/image", headers=ann)
    assert first.status_code == 200 and len(calls) == 1
    files = set((settings.data_dir / "facecrops").rglob("*.webp")) - before
    assert len(files) == 1 and not list((settings.data_dir / "facecrops").rglob("*.tmp"))
    second = await client.get(f"/faces/{f}/image", headers=ann)
    assert second.content == first.content and len(calls) == 1
    assert (await client.get(f"/faces/{f}/image", headers={**ann, "If-None-Match": first.headers["etag"]})).status_code == 304
    # a changed box makes a new crop
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE faces SET x = 0.1 WHERE id = :i"), {"i": f})
    third = await client.get(f"/faces/{f}/image", headers=ann)
    assert len(calls) == 2 and third.headers["etag"] != first.headers["etag"]
    # a changed revision makes a new crop
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE faces SET revision = revision + 1 WHERE id = :i"), {"i": f})
    await client.get(f"/faces/{f}/image", headers=ann)
    assert len(calls) == 3
    # concurrent first requests all get the same complete file
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE faces SET revision = revision + 1 WHERE id = :i"), {"i": f})
    rs = await aio.gather(*[client.get(f"/faces/{f}/image", headers=ann) for _ in range(8)])
    assert {r.status_code for r in rs} == {200} and len({r.content for r in rs}) == 1
    from io import BytesIO

    from PIL import Image

    Image.open(BytesIO(rs[0].content)).load()
    assert not list((settings.data_dir / "facecrops").rglob("*.tmp"))


def test_face_crop_timing(tmp_path):
    import time
    from io import BytesIO

    from PIL import Image

    from backend.api import people as people_mod

    buf = BytesIO()
    Image.effect_noise((1600, 900), 60).convert("RGB").save(buf, "WEBP", quality=80)
    preview = tmp_path / "p.webp"
    preview.write_bytes(buf.getvalue())
    box = (0.4, 0.4, 0.1, 0.2)
    n = 30
    t = time.perf_counter()
    for _ in range(n):
        people_mod._crop(preview.read_bytes(), box)
    uncached = (time.perf_counter() - t) / n
    c = tmp_path / "c" / "x.webp"
    people_mod._cached_crop(c, preview, box)
    t = time.perf_counter()
    for _ in range(n):
        people_mod._cached_crop(c, preview, box)
    cached = (time.perf_counter() - t) / n
    import pathlib

    out = pathlib.Path(__file__).resolve().parents[3] / ".work" / "group-scroll"
    out.mkdir(parents=True, exist_ok=True)
    (out / "backend.md").write_text(
        f"# Face crop cache timing (synthetic 1600x900 noise preview, {n} runs)\n\n"
        f"- uncached (read + crop + webp encode): {uncached * 1000:.2f} ms\n"
        f"- cached (read small file): {cached * 1000:.3f} ms\n",
        encoding="utf-8",
    )
    assert cached < uncached
