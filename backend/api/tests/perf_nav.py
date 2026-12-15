"""Timing at real size (run by hand, not collected): pytest -q -s backend/api/tests/perf_nav.py

Fills the throw-away test database (dropped at the end of the session) with synthetic rows.
"""

import statistics
import time

from sqlalchemy import text

N_ASSETS, N_CLUSTERS, N_FACES, N_PEOPLE = 65_000, 950, 13_500, 80


async def fill(engine, uid):
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        await conn.execute(text("INSERT INTO folders (parent_id, parent_path, name) SELECT :r, "
                                "(SELECT relative_path FROM folders WHERE id = :r), 'f' || g FROM generate_series(1, 1500) g"), {"r": root})
        await conn.execute(text(
            "INSERT INTO assets (content_hash, byte_size, mime_type, width, height, previews_at)"
            " SELECT decode(md5('a' || g) || md5('b' || g), 'hex'), 1000, 'image/jpeg', 4000, 3000, now()"
            " FROM generate_series(1, :n) g"), {"n": N_ASSETS})
        await conn.execute(text(
            "INSERT INTO asset_dates (asset_id, source, taken_at, precision)"
            " SELECT id, 'exif', timestamp '1998-01-01' + (random() * 9000) * interval '1 day'"
            " + (id % 7) * interval '1 hour', 'second' FROM assets WHERE id % 20 <> 0"))
        await conn.execute(text(
            "INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
            " SELECT a.id, f.id, f.relative_path, 'img' || a.id || '.jpg', 1000, 1"
            " FROM (SELECT id, row_number() OVER (ORDER BY id) rn FROM assets) a"
            " JOIN (SELECT id, relative_path, row_number() OVER (ORDER BY id) rn FROM folders WHERE parent_id = :r) f"
            "   ON f.rn = 1 + a.rn % 1500"), {"r": root})
        await conn.execute(text("INSERT INTO ai_models (kind, provider, name, version, is_active) VALUES ('face', 'local', 'm', '1', true)"))
        await conn.execute(text("INSERT INTO face_clusters (model_id) SELECT (SELECT id FROM ai_models) FROM generate_series(1, :n)"), {"n": N_CLUSTERS})
        await conn.execute(text("INSERT INTO persons (name, created_by) SELECT 'p' || g, :u FROM generate_series(1, :n) g"), {"u": uid, "n": N_PEOPLE})
        await conn.execute(text(
            "INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, cluster_id, person_id, person_status, decided_by, decided_at)"
            " SELECT (SELECT min(id) FROM assets) + (g * 4801) % :na, (SELECT id FROM ai_models), 0.1, 0.1, 0.2, 0.2, 0.9,"
            " array_fill(0.1::real, ARRAY[512])::vector,"
            " CASE WHEN g % 3 = 0 THEN NULL ELSE (SELECT min(id) FROM face_clusters) + g % :nc END,"
            " CASE WHEN g % 3 = 0 THEN (SELECT min(id) FROM persons) + g % :np END,"
            " CASE WHEN g % 3 = 0 THEN 'confirmed' ELSE 'none' END,"
            " CASE WHEN g % 3 = 0 THEN CAST(:u AS bigint) END, CASE WHEN g % 3 = 0 THEN now() END"
            " FROM generate_series(1, :nf) g"), {"na": N_ASSETS, "nc": N_CLUSTERS, "np": N_PEOPLE, "nf": N_FACES, "u": uid})
    async with engine.connect() as raw:
        conn = await raw.execution_options(isolation_level="AUTOCOMMIT")
        for t in ("assets", "asset_files", "faces", "face_clusters", "persons", "asset_dates"):
            await conn.execute(text(f"ANALYZE {t}"))


async def timed(label, call, n=5):
    ms = []
    for _ in range(n):
        t = time.perf_counter()
        r = await call()
        ms.append((time.perf_counter() - t) * 1000)
        assert r.status_code == 200, r.text
    print(f"PERF {label}: median {statistics.median(ms):.0f} ms, max {max(ms):.0f} ms")
    return r.json()


async def test_timing(client, users, engine):
    await fill(engine, users["ann"][0])
    h = users["ann"][1]

    async def query(**body):
        return await client.post("/assets/query", headers=h, json={"limit": 200, **body})

    for sort in ("taken_desc", "taken_asc", "added_desc", "name_asc"):
        page = await timed(f"{sort} first page", lambda: query(sort=sort))
        mid = page["items"][100]["id"]
        mid_page = await timed(f"{sort} start asset (near top)", lambda: query(sort=sort, start={"asset_id": mid}))
        far = (await query(sort=sort, limit=500, start={"at": "end"})).json()["items"][250]["id"]
        mid_page = await timed(f"{sort} start asset (end)", lambda: query(sort=sort, start={"asset_id": far}))
        await timed(f"{sort} at end", lambda: query(sort=sort, start={"at": "end"}))
        await timed(f"{sort} prev page", lambda: query(sort=sort, cursor=mid_page["prev_cursor"]))
        await timed(f"{sort} next page", lambda: query(sort=sort, cursor=mid_page["next_cursor"]))
    for sort in ("taken_desc", "taken_asc"):
        await timed(f"{sort} period year 2005", lambda: query(sort=sort, start={"period": "2005"}))
        await timed(f"{sort} period day 2005-03-04", lambda: query(sort=sort, start={"period": "2005-03-04"}))
        await timed(f"{sort} at undated", lambda: query(sort=sort, start={"at": "undated"}))
    await timed("timeline day", lambda: client.post("/assets/timeline", headers=h, json={"filter": {}, "group_by": "day"}))
    await timed("people", lambda: client.get("/people", headers=h))
    groups = await timed("face-clusters", lambda: client.get("/face-clusters", headers=h, params={"limit": 100}))
    await timed("face-clusters limit 500", lambda: client.get("/face-clusters", headers=h, params={"limit": 500}))
    print("PERF groups", len(groups["items"]))
