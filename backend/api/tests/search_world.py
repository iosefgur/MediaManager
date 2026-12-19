"""One fixed, invented photo library for the search scenarios (test_search_scenarios.py).

Everything here is made up: folder, file, tag, place and person names, dates, and the vectors.
Photo vectors are built so that the cosine similarity to each "meaning word" is exactly the number
written in `emb` (the word's query vector is a unit vector on its own axis, a photo's vector holds
that similarity on the axis and fills the rest of its unit length on an axis of its own).

The library is built once per test module and removed afterwards. Photos are created in the order
of PHOTOS, so their IDs rise in that order (ties are broken by ID in some sorts).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import text

from backend.api.tests.aihelp import EMBED_MODEL, FACE_MODEL, lit, make_face, make_model, unit, wipe
from backend.api.tests.test_assets import asset, folder

# ---- meaning words: the query "word" is embedded as a unit vector on its axis -----------------
AXES = {"fossils": 0, "glacier": 1, "amber": 2, "lantern": 3}
_FILL = 100  # photo n fills its remaining length on axis _FILL + n

ORLA, ORLY, PIERS, WREN = "Orla Fenwick", "Orly Fenn", "Piers Calder", "Wren Calder"
NELL, QUIN, NOAM, MICHAL = "Nell Voss", "Quin Marlowe", "נועם לוי", "מיכל כהן"

# place name -> parent place name
PLACES = {"Quillmark": None, "Brindle Cove": "Quillmark", "Ashmere": None, "Cinder Bay": "Ashmere",
          "Glacier Fjord": None}
SETS = {"S1": ("Harbour Set", ("a01", "a02", "a04")), "S2": ("Quarry Set", ("a05", "a07", "a10"))}
CLUSTERS = {"C1": ("a04", "a05"), "C2": ("a08", "a10")}
FOLDERS = ["Harbour Days", "Quarry Trip", "Marsh Walk", "Loose Shots", "Portrait Roll", "Skerry Crossing",
           "Dune Camp", "Reef Walk", "Tidepool"]


@dataclass
class Ph:
    key: str
    path: str  # relative path of the main file
    taken: datetime | None = None
    tags: tuple[str, ...] = ()
    rejected_tags: tuple[str, ...] = ()
    desc: str | None = None
    desc_rejected: str | None = None
    place: str | None = None
    people: tuple[str, ...] = ()  # confirmed faces
    suggested: tuple[str, ...] = ()  # suggested faces
    emb: dict[str, float] | None = None  # None: no embedding; {}: embedded, similarity 0 to every word
    status: str = "present"  # of the main file
    extra: tuple[tuple[str, str], ...] = ()  # more locations: (path, status)
    derived_from: str | None = None
    rating: int | None = None  # of user ann
    fav: bool = False  # of user ann


def d(y, m, day):
    return datetime(y, m, day, 10, 0)


PHOTOS: list[Ph] = [
    # --- the "amber" keyword, spread over folders, sets, people, groups, dates, ratings ---
    Ph("a01", "Harbour Days/IMG-1001.jpg", d(2018, 3, 5), tags=("Amber Trail",), place="Cinder Bay",
       people=(ORLA,), emb={"amber": .02}, rating=5, fav=True),
    Ph("a02", "Harbour Days/Day One/IMG-1002.jpg", d(2018, 7, 10), tags=("Amber Trail", "Dusk Light"),
       people=(ORLA, PIERS), emb={"amber": .03}, rating=3),
    Ph("a03", "Harbour Days/Day One/IMG-1003.jpg", d(2019, 1, 20), people=(PIERS,), emb={"amber": .5},
       rating=4, fav=True),
    Ph("a04", "Quarry Trip/IMG-1004.jpg", d(2019, 6, 15), tags=("Amber Trail",), emb={"amber": .04}, rating=2),
    Ph("a05", "Quarry Trip/IMG-1005.jpg", d(2020, 2, 2), emb={"amber": .3}, fav=True),
    Ph("a06", "Quarry Trip/IMG-1006.jpg", d(2020, 9, 9), tags=("Amber Trail", "Dusk Light"), people=(ORLA,),
       emb={"amber": .4}, rating=5),
    Ph("a07", "Quarry Trip/IMG-1007.jpg", None, tags=("Amber Trail",), emb={"amber": .05}),
    Ph("a08", "Marsh Walk/IMG-1008.jpg", d(2021, 5, 5), tags=("Amber Trail",), place="Ashmere", emb={"amber": .06}),
    Ph("a09", "Marsh Walk/IMG-1009.jpg", None, emb={"amber": .2}),
    Ph("a10", "Marsh Walk/IMG-1010.jpg", d(2017, 11, 11), tags=("Amber Trail", "Dusk Light"), emb={"amber": .07},
       rating=1),
    Ph("a11", "Harbour Days/IMG-1011.jpg", d(2022, 4, 4), tags=("Amber Trail",), people=(PIERS,), emb={"amber": .01}),
    Ph("a12", "Loose Shots/IMG-1012.jpg", None, emb={"amber": .09}),  # weak: 0.09, no text
    Ph("a13", "Harbour Days/Day One/[Originals]/IMG-1013.jpg", d(2018, 5, 5), tags=("Amber Trail",),
       emb={"amber": .9}),  # hidden: its only file is in an [Originals] folder
    Ph("a14", "Quarry Trip/IMG-1014.jpg", d(2019, 9, 9), tags=("Amber Trail",), emb={"amber": .9},
       status="missing"),  # its only file is gone
    # --- meaning only ("fossils"): exact similarities around the two cut-offs ---
    Ph("f1", "Loose Shots/IMG-2001.jpg", d(2016, 1, 1), emb={"fossils": .62}),
    Ph("f2", "Loose Shots/IMG-2002.jpg", d(2016, 2, 1), emb={"fossils": .35}),
    Ph("f3", "Loose Shots/IMG-2003.jpg", d(2016, 3, 1), emb={"fossils": .102}),
    Ph("f4", "Loose Shots/IMG-2004.jpg", d(2016, 4, 1), emb={"fossils": .098}),
    Ph("f5", "Loose Shots/IMG-2005.jpg", d(2016, 5, 1), emb={"fossils": .082}),
    Ph("f6", "Loose Shots/IMG-2006.jpg", d(2016, 6, 1), emb={"fossils": .078}),
    # --- hidden original, its edit, a photo whose file is gone: found by no search ---
    Ph("oh", "Quarry Trip/[Originals]/IMG-2101.jpg", d(2018, 1, 2), tags=("Obsidian Seam",), people=(ORLA,),
       emb={"fossils": .9}),
    Ph("ov", "Quarry Trip/IMG-2102.jpg", d(2018, 1, 3), tags=("Obsidian Seam",), derived_from="oh"),
    Ph("ms", "Quarry Trip/IMG-2103.jpg", d(2018, 1, 4), tags=("Basalt Flow",), people=(PIERS,),
       emb={"fossils": .9}, status="missing"),
    # --- text only: tag, place and its parent, description, file name, folder name ---
    Ph("z1", "Loose Shots/IMG-3001.jpg", d(2014, 5, 1), tags=("Zinnia Garden",)),
    Ph("z2", "Loose Shots/IMG-3002.jpg", d(2014, 6, 1), tags=("Wild Zinnia",)),
    Ph("pl1", "Loose Shots/IMG-3003.jpg", d(2014, 7, 1), place="Brindle Cove"),
    Ph("pl2", "Loose Shots/IMG-3004.jpg", d(2014, 8, 1), place="Quillmark"),
    Ph("d1", "Loose Shots/IMG-3005.jpg", d(2014, 9, 1), desc="A Heron over the Reeds"),
    Ph("r1", "Loose Shots/IMG-3006.jpg", d(2014, 10, 1), rejected_tags=("Pelican Pier",),
       desc_rejected="Pelican nesting season"),
    Ph("r2", "Loose Shots/IMG-3007.jpg", d(2014, 11, 1), tags=("Pelican Pier",)),
    Ph("k1", "Loose Shots/kestrel_nest.jpg", d(2014, 12, 1)),
    Ph("sk1", "Skerry Crossing/IMG-3009.jpg", d(2015, 1, 1)),
    Ph("sk2", "Skerry Crossing/cormorant_wing.jpg", d(2015, 2, 1)),
    Ph("y1", "Loose Shots/IMG-3011.jpg", d(2015, 3, 1), tags=("Mary's Quay",)),
    Ph("l1", "Loose Shots/IMG-3012.jpg", d(2015, 4, 1), tags=("Offer 50% day",)),
    Ph("l2", "Loose Shots/IMG-3013.jpg", d(2015, 5, 1), tags=("Offer 500 day",)),
    Ph("l3", "Loose Shots/IMG-3014.jpg", d(2015, 6, 1), tags=("kiln_works",)),
    Ph("l4", "Loose Shots/IMG-3015.jpg", d(2015, 7, 1), tags=("kilnxworks",)),
    Ph("h1", "Loose Shots/IMG-3016.jpg", d(2015, 8, 1), tags=("מִגְדָּלוֹר",)),  # with vowel points
    Ph("h2", "Loose Shots/מפרץ.jpg", d(2015, 9, 1)),
    # --- meaning and text together ("glacier") ---
    Ph("g1", "Loose Shots/IMG-3101.jpg", d(2015, 10, 1), tags=("Glacier Walk",), emb={"glacier": .55}),
    Ph("g2", "Loose Shots/IMG-3102.jpg", d(2015, 11, 1), tags=("Glacier Walk",), emb={"glacier": .02}),
    Ph("g3", "Loose Shots/IMG-3103.jpg", d(2015, 12, 1), place="Glacier Fjord", emb={"glacier": .03}),
    Ph("g4", "Loose Shots/IMG-3104.jpg", d(2016, 7, 1), emb={"glacier": .8}),
    Ph("g5", "Loose Shots/IMG-3105.jpg", d(2016, 8, 1), emb={"glacier": .3}),
    Ph("g6", "Loose Shots/glacier_view.jpg", d(2016, 9, 1), emb={"glacier": .01}),
    # --- one photo, several locations; one more in the same folder ---
    Ph("dup", "Dune Camp/IMG-4001.jpg", d(2016, 5, 1),
       extra=(("Reef Walk/IMG-4002.jpg", "present"), ("Dune Camp/[Originals]/ghostwave.jpg", "present"))),
    Ph("dup2", "Dune Camp/IMG-4003.jpg", d(2016, 5, 2)),
    # --- people ---
    Ph("o1", "Portrait Roll/IMG-5001.jpg", d(2015, 5, 1), people=(ORLA,)),
    Ph("op1", "Portrait Roll/IMG-5002.jpg", d(2016, 4, 4), people=(ORLA, PIERS)),
    Ph("o2", "Portrait Roll/IMG-5003.jpg", d(2017, 8, 8), people=(ORLA,), tags=("Lantern Walk",),
       emb={"lantern": .01}),
    Ph("o3", "Portrait Roll/IMG-5004.jpg", d(2019, 10, 10), people=(ORLA,), emb={"lantern": .4}),
    Ph("op2", "Portrait Roll/IMG-5005.jpg", d(2021, 12, 12), people=(ORLA, PIERS), emb={"lantern": .15}),
    Ph("ow1", "Portrait Roll/IMG-5006.jpg", d(2023, 3, 3), people=(ORLA, WREN), emb={"lantern": .09}),
    Ph("p1", "Portrait Roll/IMG-5007.jpg", d(2014, 2, 2), people=(PIERS,), suggested=(NELL,),
       emb={"lantern": .9}),
    Ph("w1", "Portrait Roll/IMG-5008.jpg", d(2013, 3, 3), people=(WREN,)),
    Ph("w2", "Portrait Roll/IMG-5009.jpg", d(2022, 2, 2), people=(WREN,)),
    Ph("n1", "Portrait Roll/IMG-5010.jpg", d(2012, 1, 1), people=(NELL,)),
    Ph("qs", "Portrait Roll/IMG-5011.jpg", d(2010, 1, 1), suggested=(QUIN, ORLA)),
    Ph("m1", "Portrait Roll/IMG-5012.jpg", d(2011, 1, 1), people=(ORLY,)),  # Orly Fenn is merged into Orla
    Ph("hp1", "Portrait Roll/IMG-5013.jpg", d(2014, 7, 7), people=(NOAM,)),
    Ph("hp2", "Portrait Roll/IMG-5014.jpg", d(2016, 7, 7), people=(NOAM, MICHAL)),
    Ph("nl1", "Portrait Roll/IMG-5015.jpg", d(2020, 1, 1), tags=("Orla Lantern Festival",)),
    # --- the photo the change scenarios work on ---
    Ph("mv1", "Loose Shots/IMG-5101.jpg", d(2016, 6, 6)),
]

PEOPLE = [ORLA, ORLY, PIERS, WREN, NELL, QUIN, NOAM, MICHAL]


def vector(sims: dict[str, float], n: int) -> list[float]:
    """A unit vector whose similarity to the query vector of each word in `sims` is exactly that value."""
    left = 1.0 - sum(v * v for v in sims.values())
    assert left >= -1e-12, sims
    parts = [(AXES[w], v) for w, v in sims.items() if v] + [(_FILL + n, math.sqrt(max(left, 0.0)))]
    return unit(768, *parts)


@dataclass
class World:
    ids: dict[str, int] = field(default_factory=dict)  # photo key -> asset ID
    paths: dict[int, str] = field(default_factory=dict)  # asset ID -> relative path of its main file
    persons: dict[str, int] = field(default_factory=dict)
    tags: dict[str, int] = field(default_factory=dict)
    sets: dict[str, int] = field(default_factory=dict)
    clusters: dict[str, int] = field(default_factory=dict)
    places: dict[str, int] = field(default_factory=dict)
    folders: dict[str, int] = field(default_factory=dict)
    embed_model: int = 0
    face_model: int = 0
    ann: int = 0
    root: int = 0

    def path(self, key: str) -> str:
        return self.paths[self.ids[key]]


async def reset_library(engine) -> None:
    """Remove every photo and what hangs on it, and the folders this module makes (test database only)."""
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL session_replication_role = replica"))
        tables = (await conn.execute(text(
            "SELECT DISTINCT c.table_name FROM information_schema.columns c"
            " JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name"
            " WHERE c.table_schema = 'public' AND c.column_name = 'asset_id' AND t.table_type = 'BASE TABLE'"))).scalars().all()
        for name in tables:
            await conn.execute(text(f'DELETE FROM "{name}"'))
        for name in ("set_items", "sets", "asset_tags", "tags", "places", "assets"):
            await conn.execute(text(f"DELETE FROM {name}"))
        for name in FOLDERS:
            await conn.execute(text("DELETE FROM folders WHERE relative_path = :n OR relative_path LIKE :l"),
                               {"n": name, "l": name + "/%"})
    await wipe(engine)


async def _folder(conn, world: World, rel: str) -> int:
    if rel in world.folders:
        return world.folders[rel]
    parent_rel, _, name = rel.rpartition("/")
    parent = await _folder(conn, world, parent_rel) if parent_rel else world.root
    world.folders[rel] = await folder(conn, parent, name)
    return world.folders[rel]


async def build(engine, users) -> World:
    await reset_library(engine)
    w = World(ann=users["ann"][0])
    async with engine.begin() as conn:
        w.root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
    w.embed_model = await make_model(engine, "embedding", EMBED_MODEL)
    w.face_model = await make_model(engine, "face", FACE_MODEL)
    async with engine.begin() as conn:
        for name, parent in PLACES.items():
            w.places[name] = (await conn.execute(
                text("INSERT INTO places (kind, name, parent_id, lat, lon, created_by)"
                     " VALUES ('custom', :n, :p, :la, :lo, :u) RETURNING id"),
                {"n": name, "p": w.places.get(parent) if parent else None, "u": w.ann,
                 "la": 10.0 + len(w.places), "lo": 20.0 + len(w.places)})).scalar_one()
        for name in PEOPLE:
            w.persons[name] = (await conn.execute(
                text("INSERT INTO persons (name, created_by) VALUES (:n, :u) RETURNING id"),
                {"n": name, "u": w.ann})).scalar_one()
        for key, (name, _) in SETS.items():
            w.sets[key] = (await conn.execute(text("INSERT INTO sets (owner_id, name) VALUES (:u, :n) RETURNING id"),
                                              {"u": w.ann, "n": name})).scalar_one()
    for key in CLUSTERS:
        async with engine.begin() as conn:
            w.clusters[key] = (await conn.execute(text("INSERT INTO face_clusters (model_id) VALUES (:m) RETURNING id"),
                                                  {"m": w.face_model})).scalar_one()
    face_n = 0
    for n, ph in enumerate(PHOTOS):
        async with engine.begin() as conn:
            parent = ph.path.rpartition("/")[0]
            fid = await _folder(conn, w, parent)
            file_name = ph.path.rpartition("/")[2]
            derived = w.ids[ph.derived_from] if ph.derived_from else None
            aid, _ = await asset(conn, fid, file_name, ph.taken, status=ph.status, derived_from=derived)
            w.ids[ph.key], w.paths[aid] = aid, ph.path
            for extra_path, extra_status in ph.extra:
                efid = await _folder(conn, w, extra_path.rpartition("/")[0])
                await conn.execute(
                    text("INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, status,"
                         " missing_since) SELECT :a, f.id, f.relative_path, :n, 100, 1, :st,"
                         " CASE WHEN CAST(:st AS text) = 'missing' THEN now() END FROM folders f WHERE f.id = :f"),
                    {"a": aid, "f": efid, "n": extra_path.rpartition("/")[2], "st": extra_status})
            for tag in (*ph.tags, *ph.rejected_tags):
                tid = w.tags.get(tag)
                if tid is None:
                    tid = w.tags[tag] = (await conn.execute(
                        text("INSERT INTO tags (name) VALUES (:n) RETURNING id"), {"n": tag})).scalar_one()
                await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status)"
                                        " VALUES (:a, :t, 'rule', 'auto')"), {"a": aid, "t": tid})
                if tag in ph.rejected_tags:
                    await conn.execute(text("UPDATE asset_tags SET source = 'human', status = 'rejected',"
                                            " decided_by = :u, decided_at = now() WHERE asset_id = :a AND tag_id = :t"),
                                       {"a": aid, "t": tid, "u": w.ann})
            for body, status in ((ph.desc, "confirmed"), (ph.desc_rejected, "rejected")):
                if body:
                    await conn.execute(text(
                        "INSERT INTO asset_descriptions (asset_id, source, language, body, status, decided_by, decided_at)"
                        " VALUES (:a, 'human', 'en', :b, :s, :u, now())"), {"a": aid, "b": body, "s": status, "u": w.ann})
            if ph.place:
                await conn.execute(text(
                    "INSERT INTO asset_locations (asset_id, source, place_id, status, decided_by, decided_at)"
                    " VALUES (:a, 'human', :p, 'confirmed', :u, now())"),
                    {"a": aid, "p": w.places[ph.place], "u": w.ann})
            if ph.rating or ph.fav:
                await conn.execute(text("INSERT INTO user_asset_state (user_id, asset_id, rating, is_favourite)"
                                        " VALUES (:u, :a, :r, :f)"), {"u": w.ann, "a": aid, "r": ph.rating, "f": ph.fav})
            for key, (_, members) in SETS.items():
                if ph.key in members:
                    await conn.execute(text("INSERT INTO set_items (set_id, asset_id, position, added_by)"
                                            " VALUES (:s, :a, :p, :u)"),
                                       {"s": w.sets[key], "a": aid, "p": members.index(ph.key) + 1, "u": w.ann})
            if ph.emb is not None:
                await conn.execute(text("INSERT INTO asset_embeddings (asset_id, model_id, embedding)"
                                        " VALUES (:a, :m, CAST(:e AS vector))"),
                                   {"a": aid, "m": w.embed_model, "e": lit(vector(ph.emb, n))})
        for who, status in [(p, "confirmed") for p in ph.people] + [(p, "suggested") for p in ph.suggested]:
            face_n += 1
            await make_face(engine, aid, w.face_model, unit(512, (face_n % 512, 1.0)),
                            box=(0.1 * (face_n % 5), 0.1, 0.05, 0.05), person=w.persons[who], status=status,
                            user_id=w.ann if status == "confirmed" else None, match=None if status == "confirmed" else .9)
        for cluster, members in CLUSTERS.items():
            if ph.key in members:
                face_n += 1
                await make_face(engine, aid, w.face_model, unit(512, (face_n % 512, 1.0)), box=(0.5, 0.5, 0.05, 0.05),
                                cluster=w.clusters[cluster])
    async with engine.begin() as conn:  # Orly Fenn is merged into Orla once her face exists
        await conn.execute(text("UPDATE persons SET merged_into_id = :o WHERE id = :y"),
                           {"o": w.persons[ORLA], "y": w.persons[ORLY]})
        for word, axis in AXES.items():
            await conn.execute(text("INSERT INTO query_embeddings (model_id, query_key, embedding)"
                                    " VALUES (:m, :k, CAST(:e AS vector))"),
                               {"m": w.embed_model, "k": word, "e": lit(unit(768, (axis, 1.0)))})
    return w
