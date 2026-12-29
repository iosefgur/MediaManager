import asyncio
import json
import socket

import pytest
import uvicorn
import websockets
from sqlalchemy import text

from backend.core.events import publish
from backend.core.jobs import enqueue


@pytest.fixture(autouse=True)
async def clean(engine):
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM scan_runs"))
        await conn.execute(text("DELETE FROM jobs"))


async def test_health_and_status(client, users):
    assert (await client.get("/health")).json() == {"status": "ok"}
    s = (await client.get("/status", headers=users["ann"][1])).json()
    assert s["library_writable"] is False and s["worker_online"] is False
    assert set(s) == {"worker_online", "worker_last_seen_at", "library_available", "unavailable_source_ids", "library_writable",
                      "map_available", "video_tools_available", "gemini_enabled", "open_questions"}


async def test_worker_online_when_seen_in_last_minute(client, users, engine):
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workers (name, token_hash, last_seen_at, created_by) VALUES ('pc', :h, now(), :u)"),
            {"h": b"\1" * 32, "u": users["root"][0]},
        )
    s = (await client.get("/status", headers=users["ann"][1])).json()
    assert s["worker_online"] is True and s["worker_last_seen_at"].endswith("Z")
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM workers"))


async def test_scan_start_list_and_conflict(client, users):
    admin = users["root"][1]
    r = await client.post("/scans", headers=admin, json={})
    assert r.status_code == 202 and r.json()["status"] == "running"
    scan_id = r.json()["id"]
    again = await client.post("/scans", headers=admin, json={})
    assert (again.status_code, again.json()["code"]) == (409, "already_running")
    listed = (await client.get("/scans", headers=admin)).json()
    assert [s["id"] for s in listed["items"]] == [scan_id]
    assert (await client.post("/scans", headers=admin, json={"folder_id": 99999})).status_code == 404
    jobs = (await client.get("/jobs", headers=admin, params={"job_type": "scan_library"})).json()["items"]
    assert len(jobs) == 1 and jobs[0]["status"] == "queued"


async def test_scan_unknown_folder_and_bad_body(client, users):
    admin = users["root"][1]
    assert (await client.post("/scans", headers=admin, json={"folder_id": 99999})).json()["code"] == "not_found"
    assert (await client.post("/scans", headers=admin, json={"nope": 1})).status_code == 422


async def test_scan_issues_are_paged(client, users, engine):
    admin = users["root"][1]
    async with engine.begin() as conn:
        scan = (await conn.execute(text("INSERT INTO scan_runs (status, finished_at) VALUES ('completed', now()) RETURNING id"))).scalar_one()
        for i in range(5):
            await conn.execute(text("INSERT INTO scan_issues (scan_run_id, relative_path, code) VALUES (:s, :p, 'unreadable')"),
                               {"s": scan, "p": f"x/{i}.jpg"})
    first = (await client.get(f"/scans/{scan}/issues", headers=admin, params={"limit": 3})).json()
    assert len(first["items"]) == 3 and first["next_cursor"]
    rest = (await client.get(f"/scans/{scan}/issues", headers=admin, params={"limit": 3, "cursor": first["next_cursor"]})).json()
    assert len(rest["items"]) == 2 and rest["next_cursor"] is None
    other = await client.get(f"/scans/{scan + 1}/issues", headers=admin)
    assert other.status_code == 404
    bad = await client.get(f"/scans/{scan}/issues", headers=admin, params={"cursor": first["next_cursor"], "limit": 4})
    assert bad.status_code == 200  # limit is not part of the cursor identity
    assert (await client.get(f"/scans/{scan}/issues", headers=admin, params={"limit": 501})).status_code == 422


async def test_job_summary_list_and_retry(client, users, engine, settings):
    admin, member = users["root"][1], users["ann"][1]
    async with engine.begin() as conn:
        failed = await enqueue(conn, "make_previews", "asset:1", created_by=users["root"][0])
        await enqueue(conn, "derive_tags", "asset:2")
        await conn.execute(text("UPDATE jobs SET status = 'failed', finished_at = now(), error_code = 'x' WHERE id = :i"), {"i": failed})
        write = await enqueue(conn, "write_xmp", "asset:3")
        await conn.execute(text("UPDATE jobs SET status = 'failed', finished_at = now() WHERE id = :i"), {"i": write})
    rows = {r["job_type"]: r for r in (await client.get("/jobs/summary", headers=member)).json()["items"]}
    assert len(rows) == 20  # incl. undo_file_batch, suggest_groups, make_playback, borrow_from_photos and the two video-face jobs
    assert (rows["make_previews"]["failed"], rows["derive_tags"]["queued"], rows["derive_tags"]["executor"]) == (1, 1, "nas")

    assert (await client.get("/jobs", headers=member)).status_code == 403
    only_failed = (await client.get("/jobs", headers=admin, params={"status": "failed", "limit": 1})).json()
    assert len(only_failed["items"]) == 1 and only_failed["next_cursor"]
    assert (await client.get("/jobs", headers=admin, params={"status": "bogus"})).status_code == 422
    assert (await client.get("/jobs", headers=admin, params={"status": "done", "cursor": only_failed["next_cursor"]})).json()["code"] == "invalid_cursor"

    r = await client.post(f"/jobs/{failed}/retry", headers=admin)
    assert r.status_code == 202 and r.json()["job_id"] != failed
    assert (await client.post(f"/jobs/{r.json()['job_id']}/retry", headers=admin)).json()["code"] == "conflict"
    # the failed job now has a newer job with the same key: it no longer counts
    rows = {x["job_type"]: x for x in (await client.get("/jobs/summary", headers=member)).json()["items"]}
    assert rows["make_previews"]["failed"] == 0 and rows["write_xmp"]["failed"] == 1
    listed = (await client.get("/jobs", headers=admin, params={"status": "failed"})).json()["items"]
    assert [j["id"] for j in listed] == [write]
    assert (await client.post("/jobs/99999/retry", headers=admin)).status_code == 404
    ro = await client.post(f"/jobs/{write}/retry", headers=admin)  # the library is read-only
    assert (ro.status_code, ro.json()["code"]) == (409, "library_read_only")


async def test_many_replaced_failed_jobs_use_joins(client, users, engine):
    from backend.api.system import JOB_SUMMARY_SQL

    admin, member = users["root"][1], users["ann"][1]
    async with engine.begin() as conn:
        # 3000 keys: a failed job and a newer failed job with the same key
        await conn.execute(text(
            "INSERT INTO jobs (job_type, dedupe_key, priority, max_attempts, status, finished_at)"
            " SELECT 'make_previews', 'asset:' || (g % 3000), 0, 3, 'failed', now()"
            " FROM generate_series(1, 6000) g ORDER BY g"
        ))
        lone = (await conn.execute(text(
            "INSERT INTO jobs (job_type, dedupe_key, priority, max_attempts, status, finished_at)"
            " VALUES ('derive_tags', 'asset:lone', 0, 3, 'failed', now()) RETURNING id"
        ))).scalar_one()
        await conn.execute(text("ANALYZE jobs"))
    # keys repeat only twice, so the older 3000 are replaced and the newer 3000 still count
    rows = {r["job_type"]: r for r in (await client.get("/jobs/summary", headers=member)).json()["items"]}
    assert rows["make_previews"]["failed"] == 3000 and rows["derive_tags"]["failed"] == 1
    page = (await client.get("/jobs", headers=admin, params={"status": "failed", "limit": 500})).json()
    assert len(page["items"]) == 500 and page["next_cursor"]
    only = (await client.get("/jobs", headers=admin, params={"status": "failed", "job_type": "derive_tags"})).json()
    assert [j["id"] for j in only["items"]] == [lone]
    async with engine.connect() as conn:
        plan = "\n".join(r[0] for r in await conn.execute(text("EXPLAIN " + JOB_SUMMARY_SQL)))
    assert "SubPlan" not in plan


async def _failed(conn, job_type, asset_id, finished="now() - interval '2 hours'"):
    return (await conn.execute(text(
        "INSERT INTO jobs (job_type, dedupe_key, asset_id, priority, max_attempts, status, finished_at)"
        f" VALUES (:t, :k, :a, 0, 3, 'failed', {finished}) RETURNING id"
    ), {"t": job_type, "k": f"asset:{asset_id}", "a": asset_id})).scalar_one()


async def _asset(conn, **cols):
    sets = "".join(f", {k}" for k in cols)
    vals = "".join(f", {v}" for v in cols.values())
    return (await conn.execute(text(
        f"INSERT INTO assets (content_hash, byte_size, mime_type{sets})"
        f" VALUES (sha256((random()::text || clock_timestamp()::text)::bytea), 5, 'image/jpeg'{vals}) RETURNING id"
    ))).scalar_one()


async def _embed(conn, asset_id, at):
    model = (await conn.execute(text(
        "INSERT INTO ai_models (kind, name, version) VALUES ('embedding', 'cnt', 'v1')"
        " ON CONFLICT (kind, provider, name, version) DO UPDATE SET name = 'cnt' RETURNING id"
    ))).scalar_one()
    await conn.execute(text(
        "INSERT INTO asset_embeddings (asset_id, model_id, embedding, created_at)"
        f" VALUES (:a, :m, array_fill(0, ARRAY[768])::vector, {at})"
    ), {"a": asset_id, "m": model})


async def test_failure_followed_by_result_is_not_counted(client, users, engine):
    admin, member = users["root"][1], users["ann"][1]
    async with engine.begin() as conn:
        a1 = await _asset(conn, previews_at="now() - interval '1 hour'")
        a2 = await _asset(conn, metadata_at="now() - interval '1 hour'")
        a3 = await _asset(conn)
        await _embed(conn, a3, "now() - interval '1 hour'")
        await _failed(conn, "make_previews", a1)
        await _failed(conn, "extract_metadata", a2)
        await _failed(conn, "embed_image", a3)
    rows = {r["job_type"]: r for r in (await client.get("/jobs/summary", headers=member)).json()["items"]}
    assert [rows[t]["failed"] for t in ("make_previews", "extract_metadata", "embed_image")] == [0, 0, 0]
    listed = (await client.get("/jobs", headers=admin, params={"status": "failed"})).json()["items"]
    assert listed == []


async def test_failure_after_last_result_or_without_result_counts(client, users, engine):
    admin, member = users["root"][1], users["ann"][1]
    async with engine.begin() as conn:
        a1 = await _asset(conn, previews_at="now() - interval '3 hours'")  # result older than failure
        a2 = await _asset(conn)  # no result at all
        a3 = await _asset(conn)
        await _embed(conn, a3, "now() - interval '3 hours'")
        j1 = await _failed(conn, "make_previews", a1)
        j2 = await _failed(conn, "extract_metadata", a2)
        j3 = await _failed(conn, "embed_image", a3)
    rows = {r["job_type"]: r for r in (await client.get("/jobs/summary", headers=member)).json()["items"]}
    assert [rows[t]["failed"] for t in ("make_previews", "extract_metadata", "embed_image")] == [1, 1, 1]
    listed = (await client.get("/jobs", headers=admin, params={"status": "failed"})).json()["items"]
    assert sorted(j["id"] for j in listed) == sorted([j1, j2, j3])


async def test_detect_faces_and_assetless_failures_keep_old_rule(client, users, engine):
    admin, member = users["root"][1], users["ann"][1]
    async with engine.begin() as conn:
        a = await _asset(conn, previews_at="now()", metadata_at="now()")
        faces = await _failed(conn, "detect_faces", a)
        bare = (await conn.execute(text(
            "INSERT INTO jobs (job_type, dedupe_key, priority, max_attempts, status, finished_at)"
            " VALUES ('make_previews', 'asset:none', 0, 3, 'failed', now()) RETURNING id"
        ))).scalar_one()
    rows = {r["job_type"]: r for r in (await client.get("/jobs/summary", headers=member)).json()["items"]}
    assert rows["detect_faces"]["failed"] == 1 and rows["make_previews"]["failed"] == 1
    listed = (await client.get("/jobs", headers=admin, params={"status": "failed"})).json()["items"]
    assert sorted(j["id"] for j in listed) == sorted([faces, bare])


# ---- WebSocket


@pytest.fixture
async def ws_url(app):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, port=port, lifespan="off", log_config=None, ws="websockets-sansio"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    yield f"ws://127.0.0.1:{port}/api/v1/events"
    server.should_exit = True
    await task


async def recv(ws, timeout=5):
    return json.loads(await asyncio.wait_for(ws.recv(), timeout))


async def test_ws_requires_auth_in_time(ws_url, users):
    async with websockets.connect(ws_url) as ws:
        await ws.send(json.dumps({"type": "auth", "token": "wrong"}))
        with pytest.raises(websockets.ConnectionClosed) as closed:
            await ws.recv()
        assert closed.value.rcvd.code == 4401


async def test_ws_closes_with_1009_over_4_kib(ws_url, users):
    token = users["ann"][1]["Authorization"].split()[1]
    async with websockets.connect(ws_url) as ws:
        await ws.send(json.dumps({"type": "auth", "token": token}))
        assert (await recv(ws))["type"] == "ready"
        await ws.send("x" * 5000)
        with pytest.raises(websockets.ConnectionClosed) as closed:
            while True:
                await recv(ws)
        assert closed.value.rcvd.code == 1009


async def test_ws_ready_then_events_after_commit(ws_url, users, engine):
    token = users["ann"][1]["Authorization"].split()[1]
    async with websockets.connect(ws_url) as ws:
        await ws.send(json.dumps({"type": "auth", "token": token}))
        ready = await recv(ws)
        assert ready["type"] == "ready" and "library_writable" in ready["data"]

        async with engine.connect() as conn:  # rolled back: nothing is sent
            await publish(conn, "resync", {"reason": "scan"})
            await conn.rollback()
        async with engine.begin() as conn:
            await publish(conn, "asset.changed", {"asset_ids": [1], "aspects": ["previews"]})
        event = await recv(ws)
        assert event["type"] == "asset.changed" and event["data"]["asset_ids"] == [1] and "audience" not in event


async def test_ws_audience(ws_url, users, engine):
    sockets = {}
    for name in ("root", "ann", "bob"):
        ws = await websockets.connect(ws_url)
        await ws.send(json.dumps({"type": "auth", "token": users[name][1]["Authorization"].split()[1]}))
        assert (await recv(ws))["type"] == "ready"
        sockets[name] = ws
    async with engine.begin() as conn:
        await publish(conn, "status.changed", {"x": 1}, to_admin=True)
        await publish(conn, "set.changed", {"set_id": 1, "change": "items"}, to_users=[users["ann"][0]])
        job = await enqueue(conn, "make_previews", "asset:9", created_by=users["bob"][0])
        await publish(conn, "job.changed", {"id": job})  # only the id travels; the hub loads the job
        await publish(conn, "person.changed", {"person_id": 1, "merged_into_id": None})
    got = {n: [(await recv(ws))["type"] for _ in range({"root": 3, "ann": 2, "bob": 2}[n])] for n, ws in sockets.items()}
    assert got["root"] == ["status.changed", "job.changed", "person.changed"]
    assert got["ann"] == ["set.changed", "person.changed"]
    assert got["bob"] == ["job.changed", "person.changed"]
    for ws in sockets.values():
        await ws.close()


async def test_slow_client_gets_one_resync(app, users):
    sub = app.state.hub.subscribe(users["ann"][0], False)
    try:
        for i in range(501):
            sub.push(json.dumps({"type": "asset.changed", "n": i}))
        assert sub.queue.qsize() == 1
        assert json.loads(sub.queue.get_nowait())["data"]["reason"] == "events_lost"
    finally:
        app.state.hub.unsubscribe(sub)


async def test_only_library_scan_job_conflicts_and_stuck_scan_resumes(client, users, engine):
    admin = users["root"][1]
    async with engine.begin() as conn:  # the watcher's folder scan does not block a library scan
        await enqueue(conn, "scan_library", "folder:2020/05", payload={"folder_path": "2020/05"})
    first = await client.post("/scans", headers=admin, json={})
    assert first.status_code == 202
    async with engine.begin() as conn:  # the job is lost; the run stays `running`
        await conn.execute(text("DELETE FROM jobs WHERE dedupe_key = 'library'"))
    again = await client.post("/scans", headers=admin, json={})
    assert again.status_code == 202 and again.json()["id"] == first.json()["id"]
    async with engine.connect() as conn:
        payload = (await conn.execute(text(
            "SELECT payload FROM jobs WHERE dedupe_key = 'library'"))).scalar_one()
    assert payload == {"scan_run_id": first.json()["id"]}
    assert (await client.post("/scans", headers=admin, json={})).status_code == 409


async def test_move_files_checks_everything_first(client, users, engine, settings):
    admin = users["root"][1]
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        h = b"\7" * 32
        a = (await conn.execute(text("INSERT INTO assets (content_hash, byte_size, mime_type) VALUES (:h, 5, 'image/jpeg') RETURNING id"), {"h": h})).scalar_one()
        f = (await conn.execute(text(
            "INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
            " VALUES (:a, :r, '', 'mv.jpg', 5, 1) RETURNING id"), {"a": a, "r": root})).scalar_one()
    move = {"file_id": f, "revision": 1, "folder_id": root}

    r = await client.post("/file-moves", headers=admin, json={"moves": [move]})
    assert (r.status_code, r.json()["code"]) == (409, "library_read_only")  # not writable

    writable = settings.model_copy(update={"library_writable": True})
    client._transport.app.state.settings = writable
    try:
        assert (await client.post("/file-moves", headers=users["ann"][1], json={"moves": [move]})).status_code == 403
        assert (await client.post("/file-moves", headers=admin, json={"moves": []})).status_code == 422
        bad = {**move, "file_id": 999999}
        assert (await client.post("/file-moves", headers=admin, json={"moves": [bad]})).status_code == 404
        old = await client.post("/file-moves", headers=admin, json={"moves": [{**move, "revision": 7}]})
        assert (old.status_code, old.json()["details"]["current_revision"]) == (409, 1)
        ext = await client.post("/file-moves", headers=admin, json={"moves": [{**move, "new_name": "x.png"}]})
        assert ext.status_code == 422
        slash = await client.post("/file-moves", headers=admin, json={"moves": [{**move, "new_name": "a/b.jpg"}]})
        assert slash.status_code == 422
        twice = await client.post("/file-moves", headers=admin, json={"moves": [move, {**move, "new_name": "MV.jpg"}]})
        assert twice.status_code == 409
        ok = await client.post("/file-moves", headers=admin, json={"moves": [{**move, "new_name": "new.jpg"}]})
        assert ok.status_code == 202
    finally:
        client._transport.app.state.settings = settings
    async with engine.connect() as conn:
        job = (await conn.execute(text("SELECT job_type, created_by, payload FROM jobs WHERE id = :i"), {"i": ok.json()["job_id"]})).one()
    assert job.created_by == users["root"][0] and job.payload == {"moves": [{**move, "new_name": "new.jpg"}]}
