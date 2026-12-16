"""Timing of searchAssets with people's names at real size (run by hand, not collected):

    pytest -q -s backend/api/tests/perf_search_people.py

Fills the throw-away test database (created and dropped by the `engine` fixtures, on the dev container)
with 5,000 persons and 100,000 photos of synthetic data, then times the new search against the code in
git HEAD (the search before people's names). Query plans of statements over 300 ms are written to
`.work/people-search/plans.txt`.
"""

import statistics
import subprocess
import sys
import time
import types
from pathlib import Path

from sqlalchemy import event, text

from backend.api.filters import AssetFilter
from backend.api.guard import CurrentUser

N_PERSONS, N_ASSETS, HEAVY_SHARE = 5_000, 100_000, 3  # the heavy person is in 3 of every 10 photos
ROOT = Path(__file__).resolve().parents[3]
PLANS = ROOT / ".work" / "people-search" / "plans.txt"


async def fill(engine, uid):
    async with engine.connect() as raw:
        auto = await raw.execution_options(isolation_level="AUTOCOMMIT")
        await auto.execute(text("DROP INDEX IF EXISTS asset_embeddings_hnsw"))
        await auto.execute(text("DROP INDEX IF EXISTS faces_confirmed_hnsw"))
        await auto.execute(text("DROP INDEX IF EXISTS faces_undecided_hnsw"))
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL session_replication_role = replica"))  # no per-row checks
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        await conn.execute(text("INSERT INTO folders (parent_id, parent_path, name) SELECT :r, "
                                "(SELECT relative_path FROM folders WHERE id = :r), 'f' || g FROM generate_series(1, 1500) g"),
                           {"r": root})
        await conn.execute(text(
            "INSERT INTO assets (content_hash, byte_size, mime_type, width, height, previews_at)"
            " SELECT decode(md5('a' || g) || md5('b' || g), 'hex'), 1000, 'image/jpeg', 4000, 3000, now()"
            " FROM generate_series(1, :n) g"), {"n": N_ASSETS})
        await conn.execute(text(
            "UPDATE assets SET taken_at = timestamp '1998-01-01' + (random() * 9000) * interval '1 day' WHERE id % 20 <> 0"))
        await conn.execute(text(
            "INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
            " SELECT a.id, f.id, f.relative_path, 'img' || a.id || '.jpg', 1000, 1"
            " FROM (SELECT id, row_number() OVER (ORDER BY id) rn FROM assets) a"
            " JOIN (SELECT id, relative_path, row_number() OVER (ORDER BY id) rn FROM folders WHERE parent_id = :r) f"
            "   ON f.rn = 1 + a.rn % 1500"), {"r": root})
        await conn.execute(text("INSERT INTO ai_models (kind, provider, name, version, is_active)"
                                " VALUES ('face', 'local', 'm', '1', true), ('embedding', 'local', 'e', '1', true)"))
        await conn.execute(text("INSERT INTO persons (name, created_by)"
                                " SELECT 'ann' || (g % 71) || ' lev' || (g / 71), :u FROM generate_series(0, :n - 1) g"),
                           {"u": uid, "n": N_PERSONS})
        face = ("INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, person_id, person_status,"
                " decided_by, decided_at) SELECT a.id, (SELECT id FROM ai_models WHERE kind = 'face'), {x}, 0.1, 0.05, 0.05,"
                " 0.9, array_fill(0.1::real, ARRAY[512])::vector, {p}, 'confirmed', :u, now()"
                " FROM (SELECT id, id - (SELECT min(id) FROM assets) AS i FROM assets) a WHERE {w}")
        base = "(SELECT min(id) FROM persons)"
        first = f"{base} + (a.i % :np)"
        second = f"{base} + ((a.i % :np) + 1 + (a.i * 31) % (:np - 1)) % :np"
        await conn.execute(text(face.format(x="0.1", p=first, w="true")), {"u": uid, "np": N_PERSONS})
        await conn.execute(text(face.format(x="0.3", p=second, w="true")), {"u": uid, "np": N_PERSONS})
        await conn.execute(text(face.format(x="0.5", p=base, w=f"a.i % 10 < {HEAVY_SHARE}"
                                            f" AND {first} <> {base} AND {second} <> {base}")), {"u": uid, "np": N_PERSONS})
        await conn.execute(text("INSERT INTO tags (name) VALUES ('zzbeach')"))
        await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status)"
                                " SELECT id, (SELECT id FROM tags WHERE name = 'zzbeach'), 'rule', 'auto'"
                                " FROM assets WHERE id % 50 = 0"))
        await conn.execute(text("CREATE TABLE perf_proto (i int PRIMARY KEY, v vector(768))"))
        await conn.execute(text("INSERT INTO perf_proto SELECT i, (SELECT array_agg((random() - 0.5)::real + g * 0 + i * 0)"
                                " FROM generate_series(1, 768) g)::vector FROM generate_series(0, 63) i"))
        await conn.execute(text("INSERT INTO asset_embeddings (asset_id, model_id, embedding)"
                                " SELECT a.id, (SELECT id FROM ai_models WHERE kind = 'embedding'),"
                                " (SELECT array_agg(x + (random() - 0.5)::real * 0.3 ORDER BY n)"  # every photo differs
                                "  FROM unnest(p.v::real[]) WITH ORDINALITY AS u(x, n))::vector"
                                " FROM assets a JOIN perf_proto p ON p.i = a.id % 64"))
    async with engine.connect() as raw:
        auto = await raw.execution_options(isolation_level="AUTOCOMMIT")
        await auto.execute(text("SET maintenance_work_mem = '1GB'"))
        t = time.perf_counter()
        await auto.execute(text("CREATE INDEX asset_embeddings_hnsw ON asset_embeddings"
                                " USING hnsw ((embedding::halfvec(768)) halfvec_cosine_ops)"))
        print(f"PERF hnsw build {time.perf_counter() - t:.0f} s")
        for table in ("assets", "asset_files", "faces", "persons", "tags", "asset_tags", "asset_embeddings"):
            await auto.execute(text(f"ANALYZE {table}"))


def load_old_search():
    """The search as it is in git HEAD, as a module of its own."""
    source = subprocess.run(["git", "show", "HEAD:backend/api/search.py"], cwd=ROOT, check=True,
                            capture_output=True).stdout.decode()
    module = types.ModuleType("backend.api.search_old")
    sys.modules[module.__name__] = module
    exec(compile(source, "search_old.py", "exec"), module.__dict__)  # noqa: S102
    return module


async def timed(label, call, n=5):
    ms, last = [], None
    for _ in range(n):
        t = time.perf_counter()
        last = await call()
        ms.append((time.perf_counter() - t) * 1000)
    print(f"PERF {label}: median {statistics.median(ms):.0f} ms, max {max(ms):.0f} ms, {len(last['items'])} items,"
          f" {last['semantic_status']}")
    return statistics.median(ms), last


async def explain_slow(engine, label, call, over_ms=300):
    """Run `call` once and write the plan of every statement that took longer than `over_ms`."""
    seen = []

    def before(conn, cursor, statement, parameters, context, executemany):
        context._t0 = time.perf_counter()

    def after(conn, cursor, statement, parameters, context, executemany):
        ms = (time.perf_counter() - context._t0) * 1000
        if ms > 50:
            print(f"      {ms:6.0f} ms  {' '.join(statement.split())[:90]}")
        if ms > over_ms:
            seen.append((ms, statement, parameters))

    sync = engine.sync_engine
    event.listen(sync, "before_cursor_execute", before)
    event.listen(sync, "after_cursor_execute", after)
    try:
        await call()
    finally:
        event.remove(sync, "before_cursor_execute", before)
        event.remove(sync, "after_cursor_execute", after)
    PLANS.parent.mkdir(parents=True, exist_ok=True)
    with PLANS.open("a", encoding="utf-8") as out:
        for ms, statement, parameters in seen:
            out.write(f"=== {label}: {ms:.0f} ms\n{statement}\n--- plan\n")
            async with engine.connect() as conn:
                rows = await conn.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + statement, parameters)
                out.writelines(r[0] + "\n" for r in rows)
            out.write("\n")
    print(f"PERF {label}: {len(seen)} statement(s) over {over_ms} ms, plans in {PLANS}")


async def test_timing(client, users, engine):
    from backend.api import search as new

    PLANS.unlink(missing_ok=True)
    await fill(engine, users["ann"][0])
    old = load_old_search()
    user = CurrentUser(id=users["ann"][0], username="ann", display_name="ann", role="member", session_id=0)

    async with engine.connect() as conn:
        some = (await conn.execute(text("SELECT name FROM persons ORDER BY id OFFSET 777 LIMIT 1"))).scalar_one()
        heavy = (await conn.execute(text("SELECT name FROM persons ORDER BY id LIMIT 1"))).scalar_one()
        pair = (await conn.execute(text(
            "SELECT p1.name, p2.name FROM faces f1 JOIN faces f2 ON f2.asset_id = f1.asset_id AND f2.id > f1.id"
            " JOIN persons p1 ON p1.id = f1.person_id JOIN persons p2 ON p2.id = f2.person_id"
            " OFFSET 4242 LIMIT 1"))).one()
        shared_first = some.split()[0]
        queries = {
            "names only, one person": some,
            "names only, heavy person (30,000 photos)": heavy,
            "names only, two names": f"{pair[0]} and {pair[1]}",
            "names only, a name that fits 70 people": shared_first,
            "name + word": f"{some} zzbeach",
            "name + word, heavy person": f"{heavy} zzbeach",
            "name + word, 70 people": f"{shared_first} zzbeach",
            "two names + word": f"{pair[0]}, {pair[1]} zzbeach",
            "no name, a tag": "zzbeach",
            "no name, two words": "zzsunset zzbeach",
        }
        # embeddings of the texts that are searched by meaning (new: the other words; old: the whole query)
        keys = ["zzbeach", "zzsunset zzbeach"]
        for q in queries.values():
            keys.append((await conn.execute(text("SELECT mm_search_key(CAST(:q AS text))"), {"q": q})).scalar_one())
    async with engine.begin() as conn:
        for n, key in enumerate(dict.fromkeys(keys)):
            await conn.execute(text(
                "INSERT INTO query_embeddings (model_id, query_key, embedding)"
                " SELECT (SELECT id FROM ai_models WHERE kind = 'embedding'), CAST(:k AS text), v"
                " FROM perf_proto WHERE i = :i"), {"k": key, "i": n % 64})

    def new_call(q):
        return lambda: new.search_assets(new.SearchBody(query=q, filter=AssetFilter()), user, engine)

    def old_call(q):
        return lambda: old.search_assets(old.SearchBody(query=q, filter=AssetFilter()), user, engine)

    for label, q in queries.items():
        ms_new, _ = await timed(f"NEW {label}", new_call(q))
        ms_old, _ = await timed(f"OLD {label}", old_call(q))
        for which, ms, call in (("NEW", ms_new, new_call(q)), ("OLD", ms_old, old_call(q))):
            if ms > 250:
                await explain_slow(engine, f"{which} {label}", call)
    # reading the names alone (the persons table is read in one query and matched in the API)
    for label, q in (("name", some), ("two names", queries["names only, two names"]), ("no name", "zzsunset zzbeach")):
        async with engine.connect() as conn:
            key = (await conn.execute(text("SELECT mm_search_key(CAST(:q AS text))"), {"q": q})).scalar_one()
            ms = []
            for _ in range(10):
                t = time.perf_counter()
                await new._recognise(conn, key)
                ms.append((time.perf_counter() - t) * 1000)
        print(f"PERF reading names, {label}: median {statistics.median(ms):.0f} ms, max {max(ms):.0f} ms")
