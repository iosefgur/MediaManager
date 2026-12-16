"""Does the index path (a person with more than _EXACT_LIMIT photos plus another word) fill the limit?

Run by hand: pytest -q -s backend/api/tests/perf_search_bursts.py   (scratch database, dropped at the end)

100,000 photos in 5,000 bursts of 20 near-identical embeddings. People: "far" ones whose photos sit
in the bursts farthest from the query (the worst case for a filtered index scan) and "spread" ones.
"""

import statistics
import time

from sqlalchemy import text

from backend.api.filters import AssetFilter
from backend.api.guard import CurrentUser

N, BURST = 100_000, 20
# name -> condition on the burst number k (0..4999); larger k lies nearer to the query
PEOPLE = {
    "zzfara": "k < 300",        # 6,000 photos, farthest from the query
    "zzfarb": "k < 1500",       # 30,000 photos, farthest
    "zzspreadc": "k % 17 = 0",  # about 6,000, everywhere
    "zzspreadd": "k % 10 < 3",  # 30,000, everywhere
}


async def fill(engine, uid):
    async with engine.connect() as raw:
        auto = await raw.execution_options(isolation_level="AUTOCOMMIT")
        await auto.execute(text("DROP INDEX IF EXISTS asset_embeddings_hnsw"))
        await auto.execute(text("DROP INDEX IF EXISTS faces_confirmed_hnsw"))
        await auto.execute(text("DROP INDEX IF EXISTS faces_undecided_hnsw"))
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL session_replication_role = replica"))
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        await conn.execute(text("INSERT INTO folders (parent_id, parent_path, name) SELECT :r, "
                                "(SELECT relative_path FROM folders WHERE id = :r), 'f' || g FROM generate_series(1, 100) g"),
                           {"r": root})
        await conn.execute(text(
            "INSERT INTO assets (content_hash, byte_size, mime_type, width, height, previews_at, taken_at)"
            " SELECT decode(md5('a' || g) || md5('b' || g), 'hex'), 1000, 'image/jpeg', 4000, 3000, now(),"
            " timestamp '2000-01-01' + g * interval '1 hour' FROM generate_series(1, :n) g"), {"n": N})
        await conn.execute(text(
            "INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
            " SELECT a.id, f.id, f.relative_path, 'img' || a.id || '.jpg', 1000, 1"
            " FROM (SELECT id, row_number() OVER (ORDER BY id) rn FROM assets) a"
            " JOIN (SELECT id, relative_path, row_number() OVER (ORDER BY id) rn FROM folders WHERE parent_id = :r) f"
            "   ON f.rn = 1 + a.rn % 100"), {"r": root})
        await conn.execute(text("INSERT INTO ai_models (kind, provider, name, version, is_active)"
                                " VALUES ('face', 'local', 'm', '1', true), ('embedding', 'local', 'e', '1', true)"))
        for name in PEOPLE:
            await conn.execute(text("INSERT INTO persons (name, created_by) VALUES (:n, :u)"), {"n": name + " x", "u": uid})
        for name, cond in PEOPLE.items():
            await conn.execute(text(
                "INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, person_id, person_status,"
                " decided_by, decided_at) SELECT a.id, (SELECT id FROM ai_models WHERE kind = 'face'), 0.1, 0.1, 0.05,"
                " 0.05, 0.9, array_fill(0.1::real, ARRAY[512])::vector, (SELECT id FROM persons WHERE name = :n),"
                " 'confirmed', :u, now() FROM (SELECT id, (id - (SELECT min(id) FROM assets)) / :b AS k FROM assets) a"
                f" WHERE {cond}"), {"n": name + " x", "u": uid, "b": BURST})
        # the query direction q; burst k lies at (k / 5000 * 3) * q plus its own random centre
        await conn.execute(text("CREATE TABLE q AS SELECT array_agg((random() - 0.5)::real ORDER BY g) AS v"
                                " FROM generate_series(1, 768) g"))
        await conn.execute(text(
            "CREATE TABLE centres AS SELECT k, (SELECT array_agg(((random() - 0.5) + k / 5000.0 * 3 * qv)::real ORDER BY n)"
            " FROM unnest((SELECT v FROM q)) WITH ORDINALITY AS u(qv, n)) AS v FROM generate_series(0, 4999) k"))
        await conn.execute(text("INSERT INTO asset_embeddings (asset_id, model_id, embedding)"
                                " SELECT a.id, (SELECT id FROM ai_models WHERE kind = 'embedding'),"
                                " (SELECT array_agg(x + (random() - 0.5)::real * 0.02 ORDER BY n)"
                                "  FROM unnest(c.v) WITH ORDINALITY AS u(x, n))::vector"
                                " FROM (SELECT id, (id - (SELECT min(id) FROM assets)) / :b AS k FROM assets) a"
                                " JOIN centres c ON c.k = a.k"), {"b": BURST})
        await conn.execute(text("INSERT INTO query_embeddings (model_id, query_key, embedding)"
                                " SELECT (SELECT id FROM ai_models WHERE kind = 'embedding'), 'zzword', v::vector FROM q"))
    async with engine.connect() as raw:
        auto = await raw.execution_options(isolation_level="AUTOCOMMIT")
        await auto.execute(text("SET maintenance_work_mem = '1GB'"))
        t = time.perf_counter()
        await auto.execute(text("CREATE INDEX asset_embeddings_hnsw ON asset_embeddings"
                                " USING hnsw ((embedding::halfvec(768)) halfvec_cosine_ops)"))
        print(f"PERF hnsw build {time.perf_counter() - t:.0f} s")
        for table in ("assets", "asset_files", "faces", "persons", "asset_embeddings"):
            await auto.execute(text(f"ANALYZE {table}"))


async def test_bursts(client, users, engine):
    from backend.api import search as new

    await fill(engine, users["ann"][0])
    user = CurrentUser(id=users["ann"][0], username="ann", display_name="ann", role="member", session_id=0)
    for name in PEOPLE:
        for limit in (200, 500):
            ms, got = [], None
            for _ in range(3):
                t = time.perf_counter()
                got = await new.search_assets(new.SearchBody(query=f"{name} zzword", limit=limit, filter=AssetFilter()),
                                              user, engine)
                ms.append((time.perf_counter() - t) * 1000)
            ids = [i["asset"]["id"] for i in got["items"]]
            async with engine.connect() as conn:  # the truth: exact order over the person's photos
                exact = [r[0] for r in await conn.execute(text(
                    "SELECT a.id FROM assets a JOIN faces f ON f.asset_id = a.id JOIN persons p ON p.id = f.person_id"
                    " JOIN asset_embeddings e ON e.asset_id = a.id, query_embeddings q"
                    " WHERE p.name = :n AND q.query_key = 'zzword'"
                    " ORDER BY e.embedding <=> q.embedding LIMIT :l"), {"n": name + " x", "l": limit})]
            print(f"PERF {name} limit {limit}: {len(ids)} items, recall of exact top {len(set(ids) & set(exact))}/{limit},"
                  f" median {statistics.median(ms):.0f} ms, max {max(ms):.0f} ms")
