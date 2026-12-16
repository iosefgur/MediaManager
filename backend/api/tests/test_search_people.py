"""People's names in searchAssets (docs/architecture.md, "People's names in a search").

Made-up names and synthetic data only.
"""

from datetime import datetime

import pytest
from sqlalchemy import text

from backend.api import search_names as sn
from backend.api.tests.aihelp import (
    EMBED_MODEL,
    FACE_MODEL,
    make_asset,
    make_face,
    make_model,
    make_person,
    unit,
    wipe,
)
from backend.api.tests.test_search import by_id, embed, query_vec, search

pytestmark = pytest.mark.usefixtures("clean")


@pytest.fixture
async def clean(engine):
    await wipe(engine)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM tags WHERE name LIKE 'srch%'"))
    yield
    await wipe(engine)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM tags WHERE name LIKE 'srch%'"))


class World:
    def __init__(self, engine, users):
        self.engine, self.users = engine, users
        self.face_model = None

    async def person(self, name):
        return await make_person(self.engine, name, self.users["ann"][0])

    async def photo(self, who=(), *, status="confirmed", taken=datetime(2012, 6, 1, 10, 0), hidden=False, name="p.jpg"):
        """A photo with one face per person in `who` (a person ID, or (ID, status))."""
        if self.face_model is None:
            self.face_model = await make_model(self.engine, "face", FACE_MODEL)
        asset = await make_asset(self.engine, name, taken=taken, in_originals=hidden)
        for n, person in enumerate(who):
            await make_face(self.engine, asset, self.face_model, unit(512, (n, 1.0)), box=(0.1 * n, 0.1, 0.05, 0.05),
                            person=person, status=status,
                            user_id=self.users["ann"][0] if status == "confirmed" else None,
                            match=None if status == "confirmed" else 0.9)
        return asset

    async def tag(self, asset, name):
        async with self.engine.begin() as conn:
            t = (await conn.execute(text("INSERT INTO tags (name) VALUES (:n) ON CONFLICT (search_key)"
                                         " DO UPDATE SET name = tags.name RETURNING id"), {"n": name})).scalar_one()
            await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status)"
                                    " VALUES (:a, :t, 'rule', 'auto')"), {"a": asset, "t": t})
        return t

    async def worker(self, seen="now()"):
        async with self.engine.begin() as conn:
            await conn.execute(text("INSERT INTO workers (name, token_hash, last_seen_at, job_types, created_by)"
                                    f" VALUES ('pc', :h, {seen}, ARRAY['embed_text'], :u)"),
                               {"h": b"\3" * 32, "u": self.users["root"][0]})

    async def jobs(self):
        async with self.engine.connect() as conn:
            return (await conn.execute(text("SELECT payload FROM jobs WHERE job_type = 'embed_text'"))).all()


@pytest.fixture
def w(engine, users):
    return World(engine, users)


def ids(r):
    return [i["asset"]["id"] for i in r["items"]]


def texts(r):
    return [p["text"] for p in r["people"]]


async def test_two_names_names_only_needs_no_embedding(client, users, engine, w):
    anna, ben = await w.person("Anna Levi"), await w.person("Ben Levi")
    both = await w.photo([anna, ben])
    await w.photo([anna])
    await w.photo([ben])
    await w.photo([])
    await w.worker()  # a worker is online, and meaning search is not ready: nothing is asked of it
    for q in ("Anna and Ben", "anna & ben", "With Ben, the Anna", "ben anna"):
        r = await search(client, users, q)
        assert ids(r) == [both] and r["semantic_status"] == "not_needed" and r["other_words"] == ""
        assert by_id(r) == {both: ["person"]}
    r = await search(client, users, "Anna and Ben")
    assert texts(r) == ["anna", "ben"]
    assert r["people"][0]["persons"] == [{"id": anna, "name": "Anna Levi"}] and r["people"][0]["person_count"] == 1
    assert await w.jobs() == []
    # the same with a ready embedding model: still not waited for, no job
    em = await make_model(engine, "embedding", EMBED_MODEL)
    await embed(engine, em, both, unit(768, (0, 1.0)))
    r = await search(client, users, "Anna and Ben")
    assert r["semantic_status"] == "not_needed" and ids(r) == [both] and await w.jobs() == []


async def test_comma_names_against_one_person_with_both_words(client, users, engine, w):
    ab = await w.person("Anna Ben")
    only = await w.photo([ab])
    other = await w.person("Ben Cohen")  # "ben" alone also fits this person, but not the same people
    await w.photo([other])
    # "anna" fits {Anna Ben}; "ben" fits {Anna Ben, Ben Cohen}: two names, both satisfied by Anna Ben
    r = await search(client, users, "Anna, Ben")
    assert texts(r) == ["anna", "ben"] and ids(r) == [only]
    # a run does not cross the comma, but without it "anna ben" is one name
    r = await search(client, users, "Anna Ben")
    assert texts(r) == ["anna ben"] and ids(r) == [only] and r["people"][0]["persons"][0]["name"] == "Anna Ben"


async def test_same_people_count_once(client, users, w):
    ab = await w.person("Anna Ben")
    p = await w.photo([ab])
    r = await search(client, users, "Anna, Ben")
    assert texts(r) == ["anna"] and r["other_words"] == "" and ids(r) == [p]
    r = await search(client, users, "anna anna")
    assert texts(r) == ["anna"]


async def test_word_order_and_whole_words(client, users, w):
    person = await w.person("Anna Ruth Levi")
    p = await w.photo([person])
    for q in ("levi anna", "Ruth Anna Levi", "anna levi"):
        r = await search(client, users, q)
        assert texts(r) == [" ".join(q.lower().split())] and ids(r) == [p] and r["other_words"] == ""
    r = await search(client, users, "ann")  # not a whole word
    assert r["people"] == [] and r["other_words"] == "ann" and r["semantic_status"] != "not_needed"
    r = await search(client, users, "anna anna levi")  # a word is used once per run
    assert texts(r) == ["anna"]  # the second name fits the same person


async def test_longest_match_first_and_name_fits_two_people(client, users, w):
    levi, cohen, plain = await w.person("Anna Levi"), await w.person("Anna Cohen"), await w.person("Anna")
    a, b, c = await w.photo([levi]), await w.photo([cohen]), await w.photo([plain])
    r = await search(client, users, "Anna")
    assert texts(r) == ["anna"] and r["people"][0]["person_count"] == 3
    assert [x["id"] for x in r["people"][0]["persons"]] == [plain, cohen, levi]  # whole name first, then by name
    assert set(ids(r)) == {a, b, c}
    r = await search(client, users, "Anna Levi")
    assert texts(r) == ["anna levi"] and ids(r) == [a]
    r = await search(client, users, "Anna Levi and Anna Cohen")
    assert texts(r) == ["anna levi", "anna cohen"] and ids(r) == []  # nobody shows both


async def test_more_than_a_hundred_people_listed_but_all_used(client, users, w):
    ids_ = [await w.person(f"Dana {chr(97 + i // 26)}{chr(97 + i % 26)}x") for i in range(102)]
    photos = [await w.photo([p]) for p in ids_]
    r = await search(client, users, "dana", limit=500)
    assert r["people"][0]["person_count"] == 102 and len(r["people"][0]["persons"]) == 100
    assert set(ids(r)) == set(photos)


async def test_hebrew_names_and_prefix(client, users, w):
    ana, ben = await w.person("אנה"), await w.person("בן")
    both = await w.photo([ana, ben])
    await w.photo([ana])
    sea = await w.tag(both, "srch בים")
    r = await search(client, users, "אנה ובן בים")
    assert texts(r) == ["אנה", "בן"] and r["other_words"] == "בים" and ids(r) == [both]
    assert by_id(r)[both] == ["person", "tag"] and sea
    r = await search(client, users, "אנה ובן")
    assert texts(r) == ["אנה", "בן"] and r["other_words"] == "" and ids(r) == [both]
    r = await search(client, users, "אנה, ובן")  # the prefix after a comma
    assert texts(r) == ["אנה", "בן"]
    r = await search(client, users, "אנה ו בן")  # "and" as a word of its own
    assert texts(r) == ["אנה", "בן"] and r["other_words"] == ""


async def test_hebrew_and_prefix_against_a_name_that_starts_with_that_letter(client, users, w):
    vered, rad, ben = await w.person("ורד"), await w.person("רד"), await w.person("בן")
    pv, pr, pb = await w.photo([vered]), await w.photo([rad]), await w.photo([ben])
    r = await search(client, users, "ורד")  # equal length: the word as written
    assert texts(r) == ["ורד"] and ids(r) == [pv]
    r = await search(client, users, "ורד ובן")
    assert texts(r) == ["ורד", "בן"] and ids(r) == []
    r = await search(client, users, "ובן")
    assert texts(r) == ["בן"] and ids(r) == [pb] and r["people"][0]["persons"][0]["id"] == ben
    r = await search(client, users, "ו")  # a lone letter is never a name
    assert r["people"] == []
    # without Vered, "ורד" is "and Rad"
    async with w.engine.begin() as conn:
        await conn.execute(text("UPDATE faces SET person_status = 'none', person_id = NULL, decided_by = NULL,"
                                " decided_at = NULL WHERE person_id = :p"), {"p": vered})
    r = await search(client, users, "ורד")
    assert texts(r) == ["רד"] and ids(r) == [pr]
    # a word that is longer when read with the prefix wins
    long_name = await w.person("בן לוי")
    pl = await w.photo([long_name])
    r = await search(client, users, "ובן לוי")
    assert texts(r) == ["בן לוי"] and ids(r) == [pl]


async def test_merged_person_old_name(client, users, engine, w):
    old, new = await w.person("Oldname Zed"), await w.person("Newname Zed")
    a, b = await w.photo([old]), await w.photo([new])
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE persons SET merged_into_id = :n WHERE id = :o"), {"n": new, "o": old})
    r = await search(client, users, "oldname")
    assert texts(r) == ["oldname"] and set(ids(r)) == {a, b}  # the survivor's photos, merged ones included
    assert r["people"][0]["persons"] == [{"id": new, "name": "Newname Zed"}] and r["people"][0]["person_count"] == 1
    r = await search(client, users, "newname oldname")  # one person: counted once as two names fitting the same
    assert texts(r) == ["newname"]
    assert set(ids(r)) == {a, b}
    # only the old person has a confirmed face: the survivor still counts
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE faces SET person_status = 'none', person_id = NULL, decided_by = NULL,"
                                " decided_at = NULL WHERE person_id = :p"), {"p": new})
    r = await search(client, users, "newname")
    assert texts(r) == ["newname"] and ids(r) == [a]


async def test_people_with_only_suggested_faces_are_not_names(client, users, w):
    guess = await w.person("Quillon")
    p = await w.photo([guess], status="suggested")
    r = await search(client, users, "quillon")
    assert r["people"] == [] and r["other_words"] == "quillon" and r["items"] == []
    assert r["semantic_status"] == "not_ready" and p
    # one confirmed face makes the person a name; a suggested photo is not a photo of them
    shown = await w.photo([guess])
    r = await search(client, users, "quillon")
    assert ids(r) == [shown] and texts(r) == ["quillon"]
    r = await search(client, users, "quillon", filter={"include_suggested_people": True})
    assert ids(r) == [shown]  # include_suggested_people does not change this


async def test_queries_without_names_are_unchanged(client, users, engine, w):
    person = await w.person("Rosa Zyx")
    await w.photo([person])
    r = await search(client, users, "Sunset Beach")
    assert r["people"] == [] and r["other_words"] == "sunset beach" and r["semantic_status"] == "not_ready"
    # tag, place, ordinary words: as before
    t = await w.photo([])
    await w.tag(t, "srch sunset beach")
    r = await search(client, users, "sunset beach")
    assert by_id(r) == {t: ["tag"]} and r["people"] == []
    # key form: punctuation stays in other_words as typed (lower case)
    r = await search(client, users, "St Mary's Church")
    assert r["people"] == [] and r["other_words"] == "st mary's church"


async def test_a_lone_letter_or_year_is_never_a_name(client, users, w):
    b, year, ab = await w.person("B"), await w.person("2014"), await w.person("Bo Kay")
    await w.photo([b]), await w.photo([year]), await w.photo([ab])
    for q in ("b", "2014", "b 2014", "B."):
        r = await search(client, users, q)
        assert r["people"] == [], q
    r = await search(client, users, "b kay")  # one word of two letters is enough ("kay")
    assert texts(r) == ["kay"] and r["other_words"] == "b"
    r = await search(client, users, "bo")
    assert texts(r) == ["bo"]


async def test_people_who_are_never_together(client, users, w):
    anna, ben = await w.person("Anna Levi"), await w.person("Ben Cohen")
    await w.photo([anna]), await w.photo([ben])
    r = await client.post("/search", headers=w.users["ann"][1], json={"query": "anna and ben"})
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == [] and body["semantic_status"] == "not_needed" and len(body["people"]) == 2


async def test_names_plus_words_with_worker_online_offline_and_timeout(client, users, engine, w, monkeypatch):
    import backend.api.search as search_module

    anna = await w.person("Anna Levi")
    em = await make_model(engine, "embedding", EMBED_MODEL)
    a1 = await w.photo([anna], taken=datetime(2011, 1, 1))
    a2 = await w.photo([anna], taken=datetime(2012, 1, 1))
    a3 = await w.photo([anna], taken=datetime(2013, 1, 1))
    hidden = await w.photo([anna], hidden=True)
    elsewhere = await w.photo([])  # not a photo of Anna: tag with the whole query
    nothing = await w.photo([])  # only the other word
    await w.tag(a1, "srch zzbeach")
    await w.tag(elsewhere, "srch anna zzbeach")
    await w.tag(nothing, "srch zzbeach")
    for photo, vec in ((a1, unit(768, (0, 1.0))), (a2, unit(768, (0, 1.0), (1, 0.5))), (a3, unit(768, (0, 1.0), (5, 6.0))),
                       (hidden, unit(768, (0, 1.0))), (elsewhere, unit(768, (0, 1.0))), (nothing, unit(768, (0, 1.0)))):
        await embed(engine, em, photo, vec)

    # offline: text only (groups 1 and 2); no job
    r = await search(client, users, "Anna zzbeach")
    assert r["semantic_status"] == "worker_offline" and r["other_words"] == "zzbeach" and texts(r) == ["anna"]
    assert ids(r) == [a1, elsewhere] and by_id(r) == {a1: ["person", "tag"], elsewhere: ["tag"]}
    assert await w.jobs() == []

    # online but too slow: timeout, only the other word is queued
    await w.worker()
    monkeypatch.setattr(search_module, "_WAIT_SECONDS", 0.4)
    r = await search(client, users, "Anna zzbeach")
    assert r["semantic_status"] == "timeout" and ids(r) == [a1, elsewhere]
    jobs = await w.jobs()
    assert [j.payload for j in jobs] == [{"text": "zzbeach"}]

    # answered: the word is embedded alone; group 3 follows, nearest first
    await query_vec(engine, em, "zzbeach", unit(768, (0, 1.0)))
    r = await search(client, users, "Anna zzbeach")
    assert r["semantic_status"] == "used"
    assert ids(r) == [a1, elsewhere, a2, a3]
    assert by_id(r) == {a1: ["meaning", "person", "tag"], elsewhere: ["tag"], a2: ["meaning", "person"],
                        a3: ["meaning", "person"]}
    assert hidden not in ids(r) and nothing not in ids(r)
    assert len(await w.jobs()) == 1  # nothing new was queued: the cached key is the other word alone
    # the filter applies to every group
    tag = await w.tag(a2, "srch keep")
    r = await search(client, users, "Anna zzbeach", filter={"tag_ids": [tag]})
    assert ids(r) == [a2]
    # limit cuts the end
    assert ids(await search(client, users, "Anna zzbeach", limit=3)) == [a1, elsewhere, a2]


async def test_other_words_not_ready_and_names_only_with_meaning_search_not_ready(client, users, w):
    anna = await w.person("Anna Levi")
    p = await w.photo([anna])
    r = await search(client, users, "anna zzbeach")
    assert r["semantic_status"] == "not_ready" and r["items"] == [] and r["other_words"] == "zzbeach"
    r = await search(client, users, "anna")
    assert r["semantic_status"] == "not_needed" and ids(r) == [p]


async def test_a_name_that_is_also_a_tag_or_word_still_finds_those_photos(client, users, w):
    rose = await w.person("Rose Cohen")
    shown = await w.photo([rose], taken=datetime(2010, 1, 1))
    flower = await w.photo([], taken=datetime(2015, 1, 1))
    await w.tag(flower, "srch rose")
    both = await w.photo([rose], taken=datetime(2012, 1, 1))
    await w.tag(both, "srch rose")
    r = await search(client, users, "Rose")
    assert texts(r) == ["rose"] and r["other_words"] == ""
    assert ids(r) == [both, shown, flower]  # people first (newest first), then the other tag matches
    assert by_id(r)[both] == ["person", "tag"] and by_id(r)[flower] == ["tag"]
    r = await search(client, users, "Rose garden")
    assert texts(r) == ["rose"] and r["other_words"] == "garden"


async def test_hidden_photos_and_filter_with_names_only_and_order(client, users, w):
    anna = await w.person("Anna Levi")
    old = await w.photo([anna], taken=datetime(2001, 1, 1))
    new = await w.photo([anna], taken=datetime(2020, 1, 1))
    undated = await w.photo([anna], taken=None)
    hidden = await w.photo([anna], hidden=True)
    r = await search(client, users, "anna")
    assert ids(r) == [new, old, undated] and hidden not in ids(r)
    r = await search(client, users, "anna", filter={"taken_from": "2010-01-01"})
    assert ids(r) == [new]
    assert ids(await search(client, users, "anna", limit=1)) == [new]


async def test_person_with_few_photos_is_ranked_by_exact_distance(client, users, engine, w):
    anna = await w.person("Anna Levi")
    em = await make_model(engine, "embedding", EMBED_MODEL)
    await w.worker()
    mine = [await w.photo([anna]) for _ in range(4)]
    vecs = [unit(768, (0, 1.0), (1, 4.0)), unit(768, (0, 1.0), (1, 1.0)), unit(768, (0, 1.0), (2, 8.0)),
            unit(768, (0, 1.0))]
    for photo, vec in zip(mine, vecs, strict=True):
        await embed(engine, em, photo, vec)
    for n in range(60):  # many nearer photos of other people; an index scan would stop among them
        other = await w.photo([])
        await embed(engine, em, other, unit(768, (0, 1.0), (2, 0.01 * n)))
    await query_vec(engine, em, "zzsea", unit(768, (0, 1.0)))
    r = await search(client, users, "anna zzsea")
    assert r["semantic_status"] == "used"
    assert ids(r) == [mine[3], mine[1], mine[0], mine[2]]


async def test_group_one_sorted_by_score_then_newest(client, users, engine, w):
    anna = await w.person("Anna Levi")
    em = await make_model(engine, "embedding", EMBED_MODEL)
    await w.worker()
    a = await w.photo([anna], taken=datetime(2010, 1, 1))
    b = await w.photo([anna], taken=datetime(2014, 1, 1))
    c = await w.photo([anna], taken=datetime(2012, 1, 1))
    for photo in (a, b, c):
        await w.tag(photo, f"srch zzkite {photo}")
        await embed(engine, em, photo, unit(768, (0, 1.0)))  # equal similarity
    await query_vec(engine, em, "zzkite", unit(768, (0, 1.0)))
    r = await search(client, users, "anna zzkite")
    assert ids(r) == [b, c, a]


# ---- the reading itself, without a database ----

def entries(*names, root=None):
    return [sn.Entry(i + 1, root or i + 1, n, sn.name_words(n.lower())) for i, n in enumerate(names)]


def read(query, *names):
    toks = sn.tokenize(query.lower(), breaks=True)
    found, used = sn.recognise(toks, entries(*names))
    return [f.text for f in found], sn.other_words(query.lower(), toks, used)


def test_reading_examples_of_the_contract():
    assert read("Anna Levi, Ben at the beach", "Anna Levi", "Ben Levi") == (["anna levi", "ben"], "beach")
    assert read("Rose garden", "Rose Cohen") == (["rose"], "garden")
    assert read("ann", "Anna Levi") == ([], "ann")
    assert read("Anna bread and butter", "Anna") == (["anna"], "bread and butter")
    assert read("St Mary's with Anna", "Anna") == (["anna"], "st mary's")
    assert read("Anna the beach", "Anna") == (["anna"], "beach")
    assert read("with Anna and, Ben", "Anna", "Ben") == (["anna", "ben"], "")
    assert read("Anna, and, Ben", "Anna", "Ben") == (["anna", "ben"], "and")  # a break ends the row


def test_reading_limits():
    names = [f"Nina{chr(97 + i)} X" for i in range(25)]
    query = " ".join(f"nina{chr(97 + i)}" for i in range(25))
    found, other = read(query, *names)
    assert len(found) == 20 and other == "ninau ninav ninaw ninax ninay"
    assert read("b", "B") == ([], "b") and read("2014", "2014") == ([], "2014")
    assert read("a b", "A B") == ([], "a b")


def test_names_with_apostrophes_and_hyphens():
    assert read("D'Arcy Smith", "Darcy Smith") == (["darcy smith"], "")
    assert read("mary-jane", "Mary Jane") == (["mary jane"], "")
    assert read("anna's beach", "Anna") == ([], "anna's beach")  # "annas" is not a name


async def test_a_person_with_very_many_photos_uses_the_index_and_the_same_order(client, users, engine, w, monkeypatch):
    import backend.api.search as search_module

    anna = await w.person("Anna Levi")
    em = await make_model(engine, "embedding", EMBED_MODEL)
    await w.worker()
    mine = [await w.photo([anna], taken=datetime(2010 + n, 1, 1)) for n in range(4)]
    await w.tag(mine[0], "srch zzowl")
    for photo, vec in zip(mine, (unit(768, (0, 1.0), (1, 4.0)), unit(768, (0, 1.0), (1, 1.0)),
                                 unit(768, (0, 1.0)), unit(768, (0, 1.0), (3, 8.0))), strict=True):
        await embed(engine, em, photo, vec)
    await query_vec(engine, em, "zzowl", unit(768, (0, 1.0)))
    small = [await search(client, users, "anna zzowl"), await search(client, users, "anna")]
    monkeypatch.setattr(search_module, "_EXACT_LIMIT", 2)  # "very many" is now more than two
    big = [await search(client, users, "anna zzowl"), await search(client, users, "anna")]
    assert [ids(r) for r in big] == [ids(r) for r in small]
    assert ids(big[0]) == [mine[0], mine[2], mine[1], mine[3]] and ids(big[1]) == mine[::-1]
    assert [r["semantic_status"] for r in big] == ["used", "not_needed"]


async def test_index_path_fills_the_limit_when_the_scan_ends_early(client, users, engine, w, monkeypatch):
    import backend.api.search as search_module

    anna = await w.person("Anna Levi")
    em = await make_model(engine, "embedding", EMBED_MODEL)
    await w.worker()
    mine = [await w.photo([anna], taken=datetime(2010 + n, 1, 1)) for n in range(6)]
    for n, photo in enumerate(mine):
        await embed(engine, em, photo, unit(768, (0, 1.0), (3, 8.0), (4 + n, 0.5)))  # far, but over the cut-off
    for n in range(40):  # nearer photos of nobody: the index scan meets them first
        await embed(engine, em, await w.photo([]), unit(768, (0, 1.0), (2, 0.01 * n)))
    await query_vec(engine, em, "zzfar", unit(768, (0, 1.0)))
    monkeypatch.setattr(search_module, "_EXACT_LIMIT", 3)   # six photos is "very many"
    monkeypatch.setattr(search_module, "_INDEX_SCAN_LIMIT", 1)  # the scan stops after one tuple
    r = await search(client, users, "anna zzfar", limit=5)
    assert r["semantic_status"] == "used" and len(r["items"]) == 5
    assert set(ids(r)) <= set(mine)
