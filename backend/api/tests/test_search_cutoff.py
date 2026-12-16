# ruff: noqa: F811
"""Cut-off for meaning, totals, sort and person_any (docs/openapi.yaml searchAssets, AssetFilter)."""

import math
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.api.tests.aihelp import EMBED_MODEL, make_model, unit
from backend.api.tests.test_search import embed, query_vec, search
from backend.api.tests.test_search_people import World, clean, ids, w  # noqa: F401

pytestmark = pytest.mark.usefixtures("clean")


def at(sim: float, axis: int = 1) -> list[float]:
    """A vector whose cosine similarity to the text vector (axis 0) is `sim`."""
    return unit(768, (0, 1.0), (axis, math.sqrt(1 / sim**2 - 1))) if sim < 1 else unit(768, (0, 1.0))


async def meaning_world(engine, w, word="zzmoss"):
    em = await make_model(engine, "embedding", EMBED_MODEL)
    await w.worker()
    await query_vec(engine, em, word, unit(768, (0, 1.0)))
    return em


async def test_plain_search_cuts_weak_meaning_but_never_text(client, users, engine, w):
    em = await meaning_world(engine, w)
    strong, edge, weak, under = [await w.photo([]) for _ in range(4)]
    texted = await w.photo([])
    for photo, sim in ((strong, 0.7), (edge, 0.101), (weak, 0.09), (under, 0.05), (texted, 0.02)):
        await embed(engine, em, photo, at(sim))
    await w.tag(texted, "srch zzmoss")
    r = await search(client, users, "zzmoss")
    assert r["semantic_status"] == "used"
    assert ids(r) == [texted, strong, edge] and [i["matched"] for i in r["items"]] == [["tag"], ["meaning"], ["meaning"]]
    assert (r["total"], r["total_is_minimum"], r["weak_count"]) == (3, False, 1)
    r = await search(client, users, "zzmoss", include_weak=True)
    assert ids(r) == [texted, strong, edge, weak] and r["weak_count"] == 0 and r["total"] == 4
    assert by_matched(r)[weak] == ["meaning"] and under not in ids(r)


def by_matched(r):
    return {i["asset"]["id"]: i["matched"] for i in r["items"]}


async def test_weak_only_gives_empty_items_but_a_count(client, users, engine, w):
    em = await meaning_world(engine, w)
    for sim in (0.09, 0.085):
        await embed(engine, em, await w.photo([]), at(sim))
    r = await search(client, users, "zzmoss")
    assert (r["items"], r["total"], r["weak_count"]) == ([], 0, 2)
    r = await search(client, users, "zzmoss", include_weak=True)
    assert len(r["items"]) == 2 and r["weak_count"] == 0


async def test_weak_count_is_zero_without_meaning(client, users, w):
    r = await search(client, users, "zzmoss")  # no model yet
    assert (r["semantic_status"], r["weak_count"], r["total"]) == ("not_ready", 0, 0)


async def test_total_is_a_minimum_when_a_candidate_limit_is_reached(client, users, engine, w, monkeypatch):
    import backend.api.search as search_module

    em = await meaning_world(engine, w)
    photos = [await w.photo([]) for _ in range(4)]
    for n, photo in enumerate(photos):
        await embed(engine, em, photo, at(0.9 - 0.1 * n))  # 0.9, 0.8, 0.7, 0.6
    monkeypatch.setattr(search_module, "_MEANING_CANDIDATES", 2)
    r = await search(client, users, "zzmoss")
    assert r["total"] == 2 and r["total_is_minimum"] is True and len(r["items"]) == 2
    monkeypatch.setattr(search_module, "_MEANING_CANDIDATES", 5)  # fewer photos than candidates: all seen
    r = await search(client, users, "zzmoss")
    assert r["total"] == 4 and r["total_is_minimum"] is False
    # the scan went past the cut-off: nothing further can reach it
    below = await w.photo([])
    await embed(engine, em, below, at(0.03))
    monkeypatch.setattr(search_module, "_MEANING_CANDIDATES", 5)
    r = await search(client, users, "zzmoss")
    assert r["total"] == 4 and r["total_is_minimum"] is False
    # text: one candidate limit
    for photo in photos[:3]:
        await w.tag(photo, f"srch zzmoss {photo}")
    monkeypatch.setattr(search_module, "_TEXT_CANDIDATES", 3)
    r = await search(client, users, "zzmoss")
    assert r["total_is_minimum"] is True


async def test_sort_by_date_chooses_the_best_first_and_puts_undated_last(client, users, engine, w):
    em = await meaning_world(engine, w)
    old = await w.photo([], taken=datetime(2001, 1, 1))
    mid = await w.photo([], taken=datetime(2005, 1, 1))
    new = await w.photo([], taken=datetime(2010, 1, 1))
    undated = await w.photo([], taken=None)
    unliked = await w.photo([], taken=datetime(2020, 1, 1))
    for photo, sim in ((old, 0.5), (mid, 0.9), (new, 0.6), (undated, 0.7), (unliked, 0.2)):
        await embed(engine, em, photo, at(sim))
    best = await search(client, users, "zzmoss")
    assert ids(best) == [mid, undated, new, old, unliked]
    assert ids(await search(client, users, "zzmoss", sort="taken_desc")) == [unliked, new, mid, old, undated]
    assert ids(await search(client, users, "zzmoss", sort="taken_asc")) == [old, mid, new, unliked, undated]
    # the best `limit` first, then by date
    assert ids(await search(client, users, "zzmoss", limit=3, sort="taken_asc")) == [mid, new, undated]
    assert ids(await search(client, users, "zzmoss", limit=3, sort="taken_desc")) == [new, mid, undated]
    assert (await client.post("/search", headers=users["ann"][1], json={"query": "x", "sort": "name"})).status_code == 422


async def test_people_and_a_word_return_only_photos_over_the_cut_off(client, users, engine, w):
    em = await meaning_world(engine, w)
    anna = await w.person("Anna Levi")
    strong, weak, under = await w.photo([anna]), await w.photo([anna]), await w.photo([anna])
    other = await w.photo([])
    for photo, sim in ((strong, 0.5), (weak, 0.09), (under, 0.02), (other, 0.9)):
        await embed(engine, em, photo, at(sim))
    r = await search(client, users, "anna zzmoss")
    assert ids(r) == [strong] and by_matched(r)[strong] == ["meaning", "person"]
    assert (r["total"], r["weak_count"], r["total_is_minimum"]) == (1, 1, False)
    r = await search(client, users, "anna zzmoss", include_weak=True)
    assert ids(r) == [strong, weak] and (r["total"], r["weak_count"]) == (2, 0)
    # a person's photo found by text stays, however far; only its `meaning` mark depends on the cut-off
    await w.tag(under, "srch zzmoss")
    r = await search(client, users, "anna zzmoss")
    assert ids(r) == [under, strong] and by_matched(r)[under] == ["person", "tag"] and r["total"] == 2


async def test_people_path_through_the_index_has_the_same_cut_off(client, users, engine, w, monkeypatch):
    import backend.api.search as search_module

    em = await meaning_world(engine, w)
    anna = await w.person("Anna Levi")
    mine = [await w.photo([anna]) for _ in range(4)]
    for photo, sim in zip(mine, (0.8, 0.3, 0.09, 0.02), strict=True):
        await embed(engine, em, photo, at(sim))
    for n in range(30):
        await embed(engine, em, await w.photo([]), at(0.95 - 0.01 * n, axis=2 + n))
    monkeypatch.setattr(search_module, "_EXACT_LIMIT", 2)
    r = await search(client, users, "anna zzmoss")
    assert ids(r) == mine[:2] and (r["weak_count"], r["total"]) == (1, 2)
    assert r["total_is_minimum"] is False  # the scan reached photos below 0.10
    r = await search(client, users, "anna zzmoss", include_weak=True)
    assert ids(r) == mine[:3]


async def test_names_only_with_limit_one_reads_the_names_and_is_a_minimum(client, users, w):
    anna = await w.person("Anna Levi")
    newest = await w.photo([anna], taken=datetime(2020, 1, 1))
    await w.photo([anna], taken=datetime(2010, 1, 1))
    r = await search(client, users, "anna", limit=1)
    assert ids(r) == [newest] and r["people"][0]["persons"][0]["id"] == anna
    assert r["total"] == 2 and r["total_is_minimum"] is True and r["semantic_status"] == "not_needed"
    r = await search(client, users, "anna")
    assert r["total"] == 2 and r["total_is_minimum"] is False


async def test_names_only_total_counts_groups_one_and_two(client, users, w):
    rose = await w.person("Rose Cohen")
    shown = await w.photo([rose])
    flower = await w.photo([])
    await w.tag(flower, "srch rose")
    r = await search(client, users, "rose")
    assert ids(r) == [shown, flower] and r["total"] == 2 and r["total_is_minimum"] is False


# ---- person_any ----


async def listed(client, users, **flt):
    r = await client.post("/assets/query", headers=users["ann"][1], json={"filter": flt, "limit": 200})
    assert r.status_code == 200, r.text
    return {i["id"] for i in r.json()["items"]}


async def test_person_any_means_one_of_each_entry(client, users, engine, w):
    a, b, c = await w.person("Ann A"), await w.person("Ben B"), await w.person("Cy C")
    pa, pb, pc = await w.photo([a]), await w.photo([b]), await w.photo([c])
    pab, pac, pbc = await w.photo([a, b]), await w.photo([a, c]), await w.photo([b, c])
    assert await listed(client, users, person_any=[[a, b]]) == {pa, pb, pab, pac, pbc}
    assert await listed(client, users, person_any=[[a, b], [c]]) == {pac, pbc}  # (a or b) and c
    assert await listed(client, users, person_any=[[a], [a, b]]) == {pa, pab, pac}  # one person satisfies both
    assert await listed(client, users, person_any=[]) == await listed(client, users)
    assert await listed(client, users, person_any=[[a, b]], person_ids=[c]) == {pac, pbc}  # both conditions
    assert await listed(client, users, person_any=[[999999]]) == set()  # unknown: nobody, never 404
    assert await listed(client, users, person_any=[[999999, c]]) == {pc, pac, pbc}
    for bad in ([[]], [[1]] * 21, [list(range(1, 102))]):
        r = await client.post("/assets/query", headers=users["ann"][1], json={"filter": {"person_any": bad}})
        assert r.status_code == 422


async def test_person_any_follows_merged_people_and_suggested_faces(client, users, engine, w):
    old, new, guess = await w.person("Old O"), await w.person("New N"), await w.person("Guess G")
    p_old, p_new = await w.photo([old]), await w.photo([new])
    p_guess = await w.photo([guess], status="suggested")
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE persons SET merged_into_id = :n WHERE id = :o"), {"n": new, "o": old})
    for entry in ([old], [new], [old, new]):  # a merged person stands for the survivor
        assert await listed(client, users, person_any=[entry]) == {p_old, p_new}
    assert await listed(client, users, person_any=[[guess]]) == set()
    assert await listed(client, users, person_any=[[guess, new]]) == {p_old, p_new}
    assert await listed(client, users, person_any=[[guess, new]], include_suggested_people=True) == {
        p_old, p_new, p_guess}


async def test_person_any_in_the_timeline_selection_and_saved_views(client, users, engine, w):
    a, b = await w.person("Ann A"), await w.person("Ben B")
    p1 = await w.photo([a], taken=datetime(2012, 1, 1))
    p2 = await w.photo([b], taken=datetime(2013, 1, 1))
    await w.photo([], taken=datetime(2013, 5, 5))
    h = users["ann"][1]
    r = await client.post("/assets/timeline", headers=h, json={"group_by": "year", "filter": {"person_any": [[a, b]]}})
    assert [(x["period"], x["count"]) for x in r.json()["buckets"]] == [("2013", 1), ("2012", 1)]
    # the same photos as the list: the date strip and the list agree
    assert await listed(client, users, person_any=[[a, b]]) == {p1, p2}
    # a selection by filter
    t = (await client.post("/tags", headers=h, json={"name": "srch any"})).json()
    body = {"selection": {"filter": {"person_any": [[a, b]]}}, "add_tag_ids": [t["id"]]}
    r = await client.post("/assets/bulk-tags", headers=h, json={**body, "dry_run": True})
    assert r.status_code == 200 and r.json()["matched"] == 2
    # a selection whose only condition is an empty person_any has no condition
    r = await client.post("/assets/bulk-tags", headers=h, json={
        "selection": {"filter": {"person_any": []}}, "add_tag_ids": [t["id"]], "dry_run": True})
    assert r.status_code == 422
    # saved views keep it as sent
    v = await client.post("/saved-views", headers=h, json={"name": "any", "filter": {"person_any": [[a, b]]}})
    assert v.status_code == 201 and v.json()["filter"]["person_any"] == [[a, b]]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM saved_views WHERE name = 'any'"))
        await conn.execute(text("DELETE FROM tags WHERE name = 'srch any'"))
