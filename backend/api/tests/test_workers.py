"""The worker protocol: tokens, claims, leases, results (docs/openapi.yaml, Worker). Synthetic data only."""

import struct

import pytest
from sqlalchemy import text

from backend.api.tests.aihelp import (
    EMBED_MODEL,
    FACE_MODEL,
    install_fake_store,
    make_asset,
    make_face,
    make_model,
    unit,
    wipe,
)
from backend.core.ai_schedule import clean_query_embeddings, queue_cluster_faces
from backend.core.jobs import enqueue

pytestmark = pytest.mark.usefixtures("clean")


@pytest.fixture
async def clean(engine):
    await wipe(engine)
    yield
    await wipe(engine)


def ref(model):
    return {"provider": model[0], "name": model[1], "version": model[2]}


MODELS = {"face": ref(FACE_MODEL), "embedding": ref(EMBED_MODEL)}


async def register(client, users, name="pc"):
    r = await client.post("/workers", headers=users["root"][1], json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["worker"], {"Authorization": f"Bearer {r.json()['token']}"}


async def queue(engine, job_type, key, asset_id=None, payload=None):
    async with engine.begin() as conn:
        return await enqueue(conn, job_type, key, asset_id, payload)


async def claim(client, h, types, limit=1, models=None, wait=0):
    return await client.post(
        "/worker/jobs/claim", headers=h,
        json={"job_types": types, "models": MODELS if models is None else models, "limit": limit, "wait_seconds": wait},
    )


async def test_register_list_revoke(client, users):
    r = await client.post("/workers", headers=users["ann"][1], json={"name": "x"})
    assert r.status_code == 403
    w, h = await register(client, users)
    assert w["job_types"] == [] and w["last_seen_at"] is None and w["revoked_at"] is None
    dup = await client.post("/workers", headers=users["root"][1], json={"name": "pc"})
    assert (dup.status_code, dup.json()["code"]) == (409, "already_exists")
    assert (await client.get("/workers", headers=users["ann"][1])).status_code == 403
    listed = (await client.get("/workers", headers=users["root"][1])).json()["items"]
    assert [x["name"] for x in listed] == ["pc"]
    assert (await claim(client, h, ["embed_text"])).status_code == 200
    # a worker token is no session, and a session no worker token
    assert (await client.get("/status", headers=h)).status_code == 401
    assert (await client.delete(f"/workers/{w['id']}", headers=users["ann"][1])).status_code == 403
    assert (await client.delete(f"/workers/{w['id']}", headers=users["root"][1])).status_code == 204
    assert (await client.delete(f"/workers/{w['id']}", headers=users["root"][1])).status_code == 204
    assert (await client.delete("/workers/999999", headers=users["root"][1])).status_code == 404
    assert (await claim(client, h, ["embed_text"])).status_code == 401
    token_hash = (await client.get("/workers", headers=users["root"][1])).json()["items"][0]
    assert "token" not in token_hash and token_hash["revoked_at"].endswith("Z")


async def test_claim_validates_models_and_sets_worker_state(client, users, engine):
    _, h = await register(client, users)
    r = await client.post("/worker/jobs/claim", headers=h, json={"job_types": ["detect_faces"], "models": {}})
    assert r.status_code == 422
    r = await client.post("/worker/jobs/claim", headers=h, json={"job_types": ["embed_text"], "models": {"face": ref(FACE_MODEL)}})
    assert r.status_code == 422
    r = await claim(client, h, ["embed_text", "embed_image"])
    assert r.json() == {"jobs": []}
    async with engine.connect() as conn:
        row = (await conn.execute(text("SELECT job_types, last_seen_at FROM workers"))).one()
        assert sorted(row.job_types) == ["embed_image", "embed_text"] and row.last_seen_at is not None
        kinds = (await conn.execute(text("SELECT kind, is_active FROM ai_models ORDER BY kind"))).all()
    assert kinds == [("embedding", True)]  # only the kinds the offered types need
    s = (await client.get("/status", headers=users["ann"][1])).json()
    assert s["worker_online"] is True


async def test_model_mismatch_and_healing(client, users, engine):
    _, h = await register(client, users)
    assert (await claim(client, h, ["detect_faces"])).status_code == 200
    other = {"face": {"provider": "local", "name": "buffalo_l", "version": "fp32-det640-2"}}
    # the active model has no results: a mistaken first start heals itself
    assert (await claim(client, h, ["detect_faces"], models=other)).status_code == 200
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT version FROM ai_models WHERE is_active AND kind = 'face'"))).scalar_one() == "fp32-det640-2"
    # with a stored result, another model is refused
    aid = await make_asset(engine, "a.jpg")
    active = (await conn_active(engine, "face"))
    await make_face(engine, aid, active, unit(512, (0, 1.0)))
    r = await claim(client, h, ["detect_faces"])
    assert (r.status_code, r.json()["code"]) == (409, "model_mismatch")
    assert r.json()["details"] == {"kind": "face", "active": other["face"]}
    # the other kind is not affected
    assert (await claim(client, h, ["embed_text"])).status_code == 200


async def conn_active(engine, kind):
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT id FROM ai_models WHERE kind = :k AND is_active"), {"k": kind})).scalar_one()


async def test_claim_inputs_leases_and_one_type_per_answer(client, users, engine, settings):
    _, h = await register(client, users)
    a1 = await make_asset(engine, "a1.jpg")
    a2 = await make_asset(engine, "a2.jpg")
    hidden = await make_asset(engine, "h.jpg", in_originals=True)
    await queue(engine, "detect_faces", f"asset:{a1}", a1)
    await queue(engine, "detect_faces", f"asset:{a2}", a2)
    await queue(engine, "embed_image", f"asset:{a1}", a1)
    await queue(engine, "embed_text", "sunset beach", None, {"text": "sunset beach"})
    await queue(engine, "describe_image", f"asset:{a1}", a1)
    r = await claim(client, h, ["detect_faces", "embed_image", "embed_text", "describe_image"], limit=5)
    jobs = r.json()["jobs"]  # embed_text has the highest priority
    assert [j["input"] for j in jobs] == [{"job_type": "embed_text", "text": "sunset beach"}]
    assert jobs[0]["lease_seconds"] == 15 and jobs[0]["attempt"] == 1 and len(jobs[0]["lease_token"]) == 36
    r = await claim(client, h, ["detect_faces", "embed_image"], limit=5)
    jobs = r.json()["jobs"]
    assert sorted(j["input"]["asset_id"] for j in jobs) == [a1, a2]  # the order inside an answer is not promised
    assert {j["input"]["job_type"] for j in jobs} == {"detect_faces"}
    assert all(j["lease_seconds"] == 300 for j in jobs)
    # describe_image is never leased now
    r = await claim(client, h, ["describe_image", "embed_image"])
    assert [j["input"]["job_type"] for j in r.json()["jobs"]] == ["embed_image"]
    assert (await claim(client, h, ["describe_image"])).json() == {"jobs": []}
    # grouping: the face count
    fm = await conn_active(engine, "face")
    await make_face(engine, a1, fm, unit(512, (0, 1.0)))
    await make_face(engine, hidden, fm, unit(512, (1, 1.0)))
    await make_face(engine, a2, fm, unit(512, (2, 1.0)), person=None)
    await queue(engine, "cluster_faces", "library", None, {})
    r = await claim(client, h, ["cluster_faces"])
    assert r.json()["jobs"][0]["input"] == {"job_type": "cluster_faces", "face_count": 2}


async def test_long_poll_wakes_up_for_new_job(client, users, engine):
    import asyncio

    _, h = await register(client, users)
    task = asyncio.create_task(claim(client, h, ["embed_text"], wait=5))
    await asyncio.sleep(0.5)
    await queue(engine, "embed_text", "waited", None, {"text": "waited"})
    r = await asyncio.wait_for(task, 4)
    assert r.json()["jobs"][0]["input"]["text"] == "waited"


async def test_heartbeat_fail_and_ownership(client, users, engine):
    _, h = await register(client, users, "one")
    _, h2 = await register(client, users, "two")
    aid = await make_asset(engine, "a.jpg")
    await queue(engine, "detect_faces", f"asset:{aid}", aid)
    job = (await claim(client, h, ["detect_faces"])).json()["jobs"][0]
    path = f"/worker/jobs/{job['id']}"
    token = job["lease_token"]
    other = await client.post(f"{path}/heartbeat", headers=h2, json={"lease_token": token})
    assert (other.status_code, other.json()["code"]) == (409, "lease_lost")
    bad = await client.post(f"{path}/heartbeat", headers=h, json={"lease_token": "x"})
    assert bad.status_code == 422
    r = await client.post(f"{path}/heartbeat", headers=h, json={"lease_token": token, "progress": {"done": 2, "total": 9}})
    assert r.status_code == 200 and r.json()["lease_expires_at"].endswith("Z")
    jobs = (await client.get("/jobs", headers=users["root"][1], params={"job_type": "detect_faces"})).json()["items"]
    assert jobs[0]["progress"] == {"done": 2, "total": 9}
    stale = await client.post(f"{path}/heartbeat", headers=h, json={"lease_token": "00000000-0000-0000-0000-000000000000"})
    assert stale.status_code == 409
    # release returns it without using an attempt
    assert (await client.post(f"{path}/fail", headers=h2, json={"lease_token": token, "action": "release"})).status_code == 409
    assert (await client.post(f"{path}/fail", headers=h, json={"lease_token": token, "action": "release"})).status_code == 204
    job = (await claim(client, h, ["detect_faces"])).json()["jobs"][0]
    assert job["attempt"] == 1
    assert (await client.post(f"/worker/jobs/{job['id']}/fail", headers=h,
                              json={"lease_token": job["lease_token"], "action": "give_up", "code": "image_unreadable", "message": "no"})).status_code == 204
    failed = (await client.get("/jobs", headers=users["root"][1], params={"status": "failed"})).json()["items"]
    assert failed[0]["error_code"] == "image_unreadable"
    assert (await client.post(f"/worker/jobs/{job['id']}/fail", headers=h, json={"lease_token": job["lease_token"], "action": "retry"})).status_code == 409


async def test_complete_checks_then_stores(client, users, engine, monkeypatch):
    store = install_fake_store(monkeypatch)
    _, h = await register(client, users)
    aid = await make_asset(engine, "a.jpg")
    await queue(engine, "embed_image", f"asset:{aid}", aid)
    job = (await claim(client, h, ["embed_image"])).json()["jobs"][0]
    path = f"/worker/jobs/{job['id']}/complete"
    good = {"job_type": "embed_image", "model": ref(EMBED_MODEL), "embedding": unit(768, (3, 1.0))}

    async def send(result, token=None):
        return await client.post(path, headers=h, json={"lease_token": token or job["lease_token"], "result": result})

    assert (await send({**good, "job_type": "detect_faces", "faces": []})).status_code == 422
    assert (await send({**good, "embedding": [0.5] * 768})).status_code == 422  # not length 1
    assert (await send({**good, "embedding": [1.0] * 5})).status_code == 422
    import json

    raw = json.dumps({"lease_token": job["lease_token"], "result": {**good, "embedding": [float("nan")] + [0.0] * 767}})
    nan = await client.post(path, headers={**h, "Content-Type": "application/json"}, content=raw)
    assert nan.status_code == 422
    assert (await send({**good, "job_type": "embed_text"})).status_code == 422  # another job type
    assert (await send(good, "00000000-0000-0000-0000-000000000000")).json()["code"] == "lease_lost"
    wrong = await send({**good, "model": {**ref(EMBED_MODEL), "version": "x"}})
    assert (wrong.status_code, wrong.json()["code"]) == (409, "model_mismatch")
    assert wrong.json()["details"]["active"] == ref(EMBED_MODEL) and store.calls == []
    async with engine.connect() as conn:  # nothing was finished
        assert (await conn.execute(text("SELECT status FROM jobs WHERE id = :i"), {"i": job["id"]})).scalar_one() == "running"
    assert (await send(good)).status_code == 204
    assert (await send(good)).status_code == 204  # repeated: stored once
    assert len(store.calls) == 1 and store.calls[0][0] == "image" and store.calls[0][1] == aid
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT status FROM jobs WHERE id = :i"), {"i": job["id"]})).scalar_one() == "done"


async def test_complete_faces_text_and_clusters(client, users, engine, monkeypatch):
    store = install_fake_store(monkeypatch)
    _, h = await register(client, users)
    aid = await make_asset(engine, "a.jpg")
    await queue(engine, "detect_faces", f"asset:{aid}", aid)
    job = (await claim(client, h, ["detect_faces"])).json()["jobs"][0]
    path = f"/worker/jobs/{job['id']}/complete"
    face = {"box": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}, "detection_score": 0.9, "embedding": unit(512, (1, 1.0))}

    async def send(faces, path=path, tok=job["lease_token"], result_extra=None):
        return await client.post(path, headers=h, json={"lease_token": tok, "result": {
            "job_type": "detect_faces", "model": ref(FACE_MODEL), "faces": faces, **(result_extra or {})}})

    outside = {**face, "box": {"x": 0.9, "y": 0.1, "w": 0.2, "h": 0.2}}
    assert (await send([outside])).status_code == 422
    assert (await send([{**face, "detection_score": 1.5}])).status_code == 422
    assert (await send([{**face, "embedding": unit(768, (1, 1.0))}])).status_code == 422
    store.fail = True  # the storing code refuses it: 422, and the job is not finished
    refused = await send([face])
    assert (refused.status_code, refused.json()["code"]) == (422, "validation_failed")
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT status FROM jobs WHERE id = :i"), {"i": job["id"]})).scalar_one() == "running"
    store.fail = False
    assert (await send([face, face])).status_code == 204
    assert store.calls == [("faces", aid, await conn_active(engine, "face"), 2)]

    await queue(engine, "embed_text", "red car", None, {"text": "red car"})
    job = (await claim(client, h, ["embed_text"])).json()["jobs"][0]
    r = await client.post(f"/worker/jobs/{job['id']}/complete", headers=h, json={"lease_token": job["lease_token"], "result": {
        "job_type": "embed_text", "model": ref(EMBED_MODEL), "embedding": unit(768, (0, 1.0))}})
    assert r.status_code == 204 and store.calls[-1][:3] == ("query", await conn_active(engine, "embedding"), "red car")

    await queue(engine, "cluster_faces", "library", None, {})
    job = (await claim(client, h, ["cluster_faces"])).json()["jobs"][0]
    cpath = f"/worker/jobs/{job['id']}/complete"

    async def groups(clusters):
        return await client.post(cpath, headers=h, json={"lease_token": job["lease_token"], "result": {
            "job_type": "cluster_faces", "model": ref(FACE_MODEL), "clusters": clusters}})

    assert (await groups([[1, 2], [2, 3]])).status_code == 422  # a face twice
    assert (await groups([[1]])).status_code == 422  # a group needs two
    assert (await groups([[1, 2, 3], [4, 5]])).status_code == 204
    assert store.calls[-1] == ("clusters", await conn_active(engine, "face"), [3, 2])


async def test_complete_without_store_is_unavailable_and_keeps_job(client, users, engine, monkeypatch):
    import sys

    monkeypatch.delitem(sys.modules, "backend.ai.store", raising=False)
    monkeypatch.setitem(sys.modules, "backend.ai", None)  # the package "is not there"
    _, h = await register(client, users)
    aid = await make_asset(engine, "a.jpg")
    await queue(engine, "embed_image", f"asset:{aid}", aid)
    job = (await claim(client, h, ["embed_image"])).json()["jobs"][0]
    r = await client.post(f"/worker/jobs/{job['id']}/complete", headers=h, json={"lease_token": job["lease_token"], "result": {
        "job_type": "embed_image", "model": ref(EMBED_MODEL), "embedding": unit(768, (3, 1.0))}})
    assert r.status_code == 503
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT status FROM jobs WHERE id = :i"), {"i": job["id"]})).scalar_one() == "running"


async def test_worker_image(client, users, engine, settings):
    _, h = await register(client, users)
    aid = await make_asset(engine, "a.jpg", with_preview=(320, 200), settings=settings)
    bare = await make_asset(engine, "b.jpg")
    assert (await client.get(f"/worker/assets/{aid}/image", headers=h)).status_code == 403
    await queue(engine, "embed_image", f"asset:{aid}", aid)
    await queue(engine, "embed_image", f"asset:{bare}", bare)
    await claim(client, h, ["embed_image"], limit=2)
    r = await client.get(f"/worker/assets/{aid}/image", headers=h)
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert r.headers["cache-control"] == "no-store" and r.content[:4] == b"RIFF"
    r = await client.get(f"/worker/assets/{bare}/image", headers=h)
    assert (r.status_code, r.json()["code"]) == (404, "preview_not_ready")
    _, h2 = await register(client, users, "other")
    assert (await client.get(f"/worker/assets/{aid}/image", headers=h2)).status_code == 403
    assert (await client.get(f"/worker/assets/{aid}/image", headers=users["root"][1])).status_code == 401


async def test_face_embeddings_stream(client, users, engine):
    _, h = await register(client, users)
    fm = await make_model(engine, "face", FACE_MODEL)
    old = await make_model(engine, "face", ("local", "old", "1"), active=False)
    a1 = await make_asset(engine, "a1.jpg")
    hidden = await make_asset(engine, "h.jpg", in_originals=True)
    f1 = await make_face(engine, a1, fm, unit(512, (0, 1.0)))
    f2 = await make_face(engine, a1, fm, unit(512, (1, 1.0)))
    await make_face(engine, hidden, fm, unit(512, (2, 1.0)))
    await make_face(engine, a1, old, unit(512, (3, 1.0)))
    from backend.api.tests.aihelp import make_person

    p = await make_person(engine, "zed", users["ann"][0])
    await make_face(engine, a1, fm, unit(512, (4, 1.0)), person=p, status="confirmed", user_id=users["ann"][0])
    assert (await client.get("/worker/face-embeddings", headers=h)).status_code == 403
    await queue(engine, "cluster_faces", "library", None, {})
    await claim(client, h, ["cluster_faces"])
    r = await client.get("/worker/face-embeddings", headers=h)
    assert r.status_code == 200 and r.headers["content-type"] == "application/octet-stream"
    assert len(r.content) == 2 * 2056
    ids = [struct.unpack_from("<q", r.content, i * 2056)[0] for i in range(2)]
    assert ids == [f1, f2]
    first = struct.unpack_from("<512f", r.content, 8)
    assert first[0] == pytest.approx(1.0) and first[1] == 0
    page = await client.get("/worker/face-embeddings", headers=h, params={"after_id": f1, "limit": 1})
    assert len(page.content) == 2056 and struct.unpack_from("<q", page.content)[0] == f2
    end = await client.get("/worker/face-embeddings", headers=h, params={"after_id": f2})
    assert end.content == b""
    assert (await client.get("/worker/face-embeddings", headers=h, params={"limit": 6000})).status_code == 422


async def test_cluster_schedule_and_query_cleanup(engine, users):
    fm = await make_model(engine, "face", FACE_MODEL)
    assert await queue_cluster_faces(engine) is False  # no faces
    a1 = await make_asset(engine, "a1.jpg")
    await make_face(engine, a1, fm, unit(512, (0, 1.0)))
    assert await queue_cluster_faces(engine) is True
    assert await queue_cluster_faces(engine) is False  # one is live
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE jobs SET status = 'done', finished_at = now(), started_at = now() WHERE job_type = 'cluster_faces'"))
    assert await queue_cluster_faces(engine) is False  # nothing new since
    await make_face(engine, a1, fm, unit(512, (1, 1.0)))
    assert await queue_cluster_faces(engine) is True
    em = await make_model(engine, "embedding", EMBED_MODEL)
    from backend.api.tests.aihelp import lit

    async with engine.begin() as conn:
        for i in range(7):
            await conn.execute(text("INSERT INTO query_embeddings (model_id, query_key, embedding, last_used_at)"
                                    " VALUES (:m, :k, CAST(:e AS vector), now() - make_interval(mins => :i))"),
                               {"m": em, "k": f"q{i}", "e": lit(unit(768, (0, 1.0))), "i": i})
    assert await clean_query_embeddings(engine, keep=5) == 2
    async with engine.connect() as conn:
        keys = sorted((await conn.execute(text("SELECT query_key FROM query_embeddings"))).scalars())
    assert keys == ["q0", "q1", "q2", "q3", "q4"]


async def test_complete_with_the_real_store(client, users, engine):
    """No fake: the functions of backend/ai store faces, embeddings and groups."""
    pytest.importorskip("backend.ai.store")
    _, h = await register(client, users)
    aid = await make_asset(engine, "a.jpg")
    await queue(engine, "detect_faces", f"asset:{aid}", aid)
    await queue(engine, "embed_image", f"asset:{aid}", aid)
    await queue(engine, "embed_text", "a key", None, {"text": "a key"})
    face = {"box": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}, "detection_score": 0.9, "embedding": unit(512, (1, 1.0))}
    results = {
        "detect_faces": {"job_type": "detect_faces", "model": ref(FACE_MODEL), "faces": [face]},
        "embed_image": {"job_type": "embed_image", "model": ref(EMBED_MODEL), "embedding": unit(768, (1, 1.0))},
        "embed_text": {"job_type": "embed_text", "model": ref(EMBED_MODEL), "embedding": unit(768, (2, 1.0))},
    }
    for job_type in ("embed_text", "detect_faces", "embed_image"):
        job = (await claim(client, h, [job_type])).json()["jobs"][0]
        r = await client.post(f"/worker/jobs/{job['id']}/complete", headers=h,
                              json={"lease_token": job["lease_token"], "result": results[job_type]})
        assert r.status_code == 204, r.text
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM faces WHERE asset_id = :a"), {"a": aid})).scalar_one() == 1
        assert (await conn.execute(text("SELECT count(*) FROM asset_embeddings WHERE asset_id = :a"), {"a": aid})).scalar_one() == 1
        assert (await conn.execute(text("SELECT count(*) FROM query_embeddings WHERE query_key = 'a key'"))).scalar_one() == 1
    # the next claim with the same models still works, and a changed model is now refused
    assert (await claim(client, h, ["detect_faces", "embed_text"])).status_code == 200
    other = {"face": {**ref(FACE_MODEL), "version": "other"}}
    assert (await claim(client, h, ["detect_faces"], models=other)).json()["code"] == "model_mismatch"


# ---- what a worker offers, over all its claim loops (search needs `embed_text`) ----


async def offered(engine, name=None):
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT name, job_types FROM workers ORDER BY id"))).all()
    return {r.name: sorted(r.job_types) for r in rows}


async def search_status(client, users, query="zzlake sunrise"):
    r = await client.post("/search", headers=users["ann"][1], json={"query": query})
    assert r.status_code == 200, r.text
    return r.json()["semantic_status"]


async def ready_for_search(engine, app, monkeypatch):
    """An active embedding model with one photo embedding, so only the worker decides the status."""
    import backend.api.search as search_module

    monkeypatch.setattr(search_module, "_WAIT_SECONDS", 0.2)
    app.state.offers.clear()


async def embed_one_photo(engine):
    model = await make_model(engine, "embedding", EMBED_MODEL)
    a = await make_asset(engine, "w.jpg")
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO asset_embeddings (asset_id, model_id, embedding)"
                                " VALUES (:a, :m, CAST(:e AS vector))"),
                           {"a": a, "m": model, "e": "[" + ",".join(["0.01"] * 768) + "]"})


async def test_other_claim_loops_do_not_hide_embed_text(client, users, engine, app, monkeypatch):
    await ready_for_search(engine, app, monkeypatch)
    await embed_one_photo(engine)
    _, h = await register(client, users)
    await claim(client, h, ["embed_text"])
    await claim(client, h, ["detect_faces"])
    await claim(client, h, ["embed_image"])
    await claim(client, h, ["detect_faces", "embed_image", "cluster_faces"])
    assert (await offered(engine))["pc"] == ["cluster_faces", "detect_faces", "embed_image", "embed_text"]
    assert await search_status(client, users) == "timeout"  # the worker is online and asked, in time


async def test_a_type_not_offered_for_a_minute_drops_out(client, users, engine, app, monkeypatch):
    await ready_for_search(engine, app, monkeypatch)
    await embed_one_photo(engine)
    worker, h = await register(client, users)
    await claim(client, h, ["embed_text"])
    await claim(client, h, ["detect_faces"])
    for t in app.state.offers[worker["id"]]:
        app.state.offers[worker["id"]][t] -= 30
    await claim(client, h, ["detect_faces"])
    assert "embed_text" in (await offered(engine))["pc"]  # offered 30 s ago
    app.state.offers[worker["id"]]["embed_text"] -= 31
    await claim(client, h, ["detect_faces"])
    assert (await offered(engine))["pc"] == ["detect_faces"]
    assert await search_status(client, users) == "worker_offline"  # its text model is not offered
    await claim(client, h, ["embed_text"])  # offered again
    assert await search_status(client, users) == "timeout"


async def test_two_workers_keep_their_own_types(client, users, engine, app, monkeypatch):
    await ready_for_search(engine, app, monkeypatch)
    _, h1 = await register(client, users, "one")
    _, h2 = await register(client, users, "two")
    await claim(client, h1, ["embed_text"])
    await claim(client, h2, ["detect_faces"])
    await claim(client, h1, ["embed_image"])
    assert await offered(engine) == {"one": ["embed_image", "embed_text"], "two": ["detect_faces"]}


async def test_restart_starts_from_the_database(client, users, engine, app, monkeypatch):
    await ready_for_search(engine, app, monkeypatch)
    worker, h = await register(client, users)
    await claim(client, h, ["embed_text"])
    app.state.offers.clear()  # the server restarted
    await claim(client, h, ["detect_faces"])
    assert (await offered(engine))["pc"] == ["detect_faces", "embed_text"]
    # what the database remembers is old: it is not trusted
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE workers SET last_seen_at = now() - interval '2 minutes'"))
    app.state.offers.clear()
    await claim(client, h, ["embed_image"])
    assert (await offered(engine))["pc"] == ["embed_image"] and worker


async def test_a_waiting_claim_keeps_its_types_offered(client, users, engine, app, monkeypatch):
    import asyncio

    await ready_for_search(engine, app, monkeypatch)
    worker, h = await register(client, users)
    task = asyncio.create_task(claim(client, h, ["embed_text"], wait=5))
    await asyncio.sleep(0.5)
    app.state.offers[worker["id"]]["embed_text"] -= 59  # about to expire
    await asyncio.sleep(2.5)  # the waiting claim looks again every two seconds
    await claim(client, h, ["detect_faces"])
    assert "embed_text" in (await offered(engine))["pc"]
    task.cancel()
