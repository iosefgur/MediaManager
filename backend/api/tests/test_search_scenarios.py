"""Search scenarios: a fixed, invented library and the exact files every search must find.

User's rule (agents.md, section 8): a search that works must keep working. Each row of SCENARIOS names
a request, then the exact total, `total_is_minimum`, `weak_count`, `semantic_status`, the recognised
people and `other_words`, and the exact photos found. Photos are written as keys of PHOTOS in
search_world.py (which also gives the relative path of each); the comparison is by relative path. A
row is `ordered` only where the contract defines the order (people groups, date sorts, score).
Never change, loosen or skip an expected value to make a row pass: only the user approves that.

Library, in short (search_world.py has every photo):
  meaning words (query vectors cached):  fossils, glacier, amber, lantern
  fossils  f1 .62  f2 .35  f3 .102 | f4 .098  f5 .082 | f6 .078  (| = cut-off 0.10, 0.08 = next border)
  amber    a01..a14: tag "Amber Trail" or meaning, spread over folders, sets, people, groups, dates,
           ratings; a12 is weak (.09); a13 hidden ([Originals] only); a14 missing
  people   Orla Fenwick (Orly Fenn merged into her), Piers Calder, Wren Calder, Nell Voss, Quin Marlowe
           (suggested faces only), Hebrew names; o*, op*, ow1, p1, w*, n1, qs, m1, hp*, nl1 (tag "Orla
           Lantern Festival" on a photo without her)
  text     z1 z2 (tag), pl1 pl2 (place, parent place), d1 (description), k1 sk1 sk2 (file/folder name),
           y1 (punctuation), l1..l4 (LIKE characters), h1 h2 (Hebrew), r1 r2 (rejected), ov oh ms dup dup2
  glacier  g1..g6: text and meaning together
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import re
from dataclasses import dataclass

import pytest
from sqlalchemy import text

import backend.api.search as search_module
from backend.api.tests import search_world as sw
from backend.api.tests.aihelp import make_face, unit
from backend.core.jobs import enqueue

pytestmark = pytest.mark.usefixtures("lib")

ORLA10 = "ow1 op2 a06 o3 a02 a01 o2 op1 o1 m1"  # photos of Orla, newest first
AMBER_BEST = "a06 a10 a08 a07 a04 a02 a01 a11 a03 a05 a09"  # the contract: by score (tag 1.5 + similarity)
AMBER_KINDS = {"a06": ["meaning", "tag"], "a03": ["meaning"], "a05": ["meaning"], "a09": ["meaning"]}


@pytest.fixture(scope="module")
async def lib(engine, users):
    world = await sw.build(engine, users)
    yield world
    await sw.reset_library(engine)


@dataclass(frozen=True)
class S:
    name: str
    body: dict
    found: str = ""  # keys of the photos found, space separated
    status: str = "worker_offline"
    total: int | None = None  # default: the number found
    minimum: bool = False
    weak: int = 0
    ordered: bool = False
    people: tuple[str, ...] = ()  # people[].text
    other: str | None = None  # other_words; default: the query, lower case
    kind: str | None = None  # every photo found has exactly this `matched`
    matched: dict | None = None  # photo key -> its `matched` (overrides `kind`)
    user: str = "ann"
    state: str | None = None
    http: int = 200
    persons: tuple[tuple[str, ...], ...] | None = None  # names of the persons of each entry of `people`
    person_counts: tuple[int, ...] | None = None


def q(query: str, **extra) -> dict:
    return {"query": query, **extra}


def words(s: str) -> list[str]:
    return s.split()


def resolve(x, w):
    """'@person:Name', '@set:S1', '@cluster:C1', '@folder:path', '@place:Name', '@tag:Name' -> ID."""
    if isinstance(x, dict):
        return {k: resolve(v, w) for k, v in x.items()}
    if isinstance(x, list):
        return [resolve(v, w) for v in x]
    if isinstance(x, str) and x.startswith("@"):
        kind, _, name = x[1:].partition(":")
        return {"person": w.persons, "set": w.sets, "cluster": w.clusters, "folder": w.folders,
                "place": w.places, "tag": w.tags}[kind][name]
    return x


def T(name, query, found="", **kw):  # words only (nothing cached, no worker)
    return S(name, q(query, **kw.pop("req", {})), found, **kw)


def M(name, query, found="", **kw):  # a cached meaning word
    return S(name, q(query, **kw.pop("req", {})), found, status="used", **kw)


def N(name, query, found="", **kw):  # only people's names
    return S(name, q(query, **kw.pop("req", {})), found, status="not_needed", other="", **kw)


def amber(name, flt, found, **kw):
    name = name if name.startswith("amber") else "amber + " + name
    kw.setdefault("status", "used")
    kw.setdefault("other", "amber")
    return S(name, q("amber", filter=flt), found, **kw)


def fossils(name, flt, found, **kw):
    return S(name, q("fossils", filter=flt, **kw.pop("req", {})), found, status="used", other="fossils", **kw)


def day(d):
    return {"taken_from": d, "taken_to": d}


SCENARIOS: list[S] = [
    # ======== meaning only: no text matches at all ("fossils") ========
    M("fossils: strong only, weak ones counted", "fossils", "f1 f2 f3", ordered=True, weak=2, kind="meaning"),
    M("fossils: capital letters and spaces", "  FOSSILS ", "f1 f2 f3", ordered=True, weak=2, other="fossils"),
    M("fossils: include_weak adds 0.098 and 0.082", "fossils", "f1 f2 f3 f4 f5", ordered=True, kind="meaning",
      req={"include_weak": True}),
    M("fossils: limit 1 keeps total and weak", "fossils", "f1", total=3, weak=2, req={"limit": 1}),
    M("fossils: limit 2", "fossils", "f1 f2", total=3, weak=2, ordered=True, req={"limit": 2}),
    M("fossils: limit 500", "fossils", "f1 f2 f3", weak=2, ordered=True, req={"limit": 500}),
    M("fossils: newest first", "fossils", "f3 f2 f1", ordered=True, weak=2, req={"sort": "taken_desc"}),
    M("fossils: oldest first", "fossils", "f1 f2 f3", ordered=True, weak=2, req={"sort": "taken_asc"}),
    M("fossils: limit 2 then newest first", "fossils", "f2 f1", total=3, weak=2, ordered=True,
      req={"limit": 2, "sort": "taken_desc"}),
    fossils("border 0.102: strong, listed", day("2016-03-01"), "f3", kind="meaning"),
    fossils("border 0.098: weak, only counted", day("2016-04-01"), "", weak=1),
    fossils("border 0.098: include_weak lists it", day("2016-04-01"), "f4", kind="meaning", req={"include_weak": True}),
    fossils("border 0.082: weak, only counted", day("2016-05-01"), "", weak=1),
    fossils("border 0.082: include_weak lists it", day("2016-05-01"), "f5", req={"include_weak": True}),
    fossils("border 0.078: under both, never found", day("2016-06-01"), "", weak=0),
    fossils("border 0.078: include_weak still not", day("2016-06-01"), "", req={"include_weak": True}),
    fossils("fossils: from a date", {"taken_from": "2016-02-15"}, "f3", weak=2),
    S("fossils: hidden original is found by the admin with versions all",
      q("fossils", filter={"versions": "all"}), "oh f1 f2 f3", status="used", other="fossils", weak=2,
      ordered=True, user="root"),
    # ======== text only, one kind at a time (nothing cached, no worker: worker_offline) ========
    T("tag: zinnia", "zinnia", "z1 z2", kind="tag"),
    T("tag: capital letters", "ZINNIA", "z1 z2", kind="tag", other="zinnia"),
    T("tag: two words, extra spaces around", "  zinnia garden  ", "z1", kind="tag", other="zinnia garden"),
    T("tag: words in the other order", "Garden   ZINNIA", "z1", kind="tag", other="garden   zinnia"),
    T("tag: words split by a tab", "zinnia\tgarden", "z1", kind="tag", other="zinnia\tgarden"),
    T("tag: three words, no tag has all", "wild zinnia garden", ""),
    T("place: the place itself", "brindle", "pl1", kind="place"),
    T("place: two words, capitals", "BRINDLE COVE", "pl1", kind="place", other="brindle cove"),
    T("place: second word only", "cove", "pl1", kind="place"),
    T("parent place: finds photos in the place and below", "quillmark", "pl1 pl2", kind="place"),
    T("parent place: photo at the parent and photo in the child", "ashmere", "a01 a08", kind="place"),
    T("description: heron", "heron", "d1", kind="description"),
    T("description: two words in another order", "reeds HERON", "d1", kind="description", other="reeds heron"),
    T("words of two different photos", "heron zinnia", ""),
    T("file name: kestrel", "kestrel", "k1", kind="file_name"),
    T("file name: two words, other order", "nest kestrel", "k1", kind="file_name"),
    T("file name: with the underscore", "kestrel_nest", "k1", kind="file_name"),
    T("file name: a number, any case", "img-3009", "sk1", kind="file_name"),
    T("folder name: skerry", "skerry", "sk1 sk2", kind="file_name"),
    T("folder and file name together", "skerry cormorant", "sk2", kind="file_name"),
    T("file name: cormorant", "cormorant", "sk2", kind="file_name"),
    T("rejected tag and description are not searched", "pelican", "r2", kind="tag"),
    T("rejected: tag name with both words", "pelican pier", "r2", kind="tag"),
    T("rejected description text", "nesting", ""),
    T("punctuation: apostrophe", "Mary's Quay", "y1", kind="tag", other="mary's quay"),
    T("punctuation: capitals and spaces", "MARY'S   quay", "y1", kind="tag", other="mary's   quay"),
    T("punctuation: word after the apostrophe", "quay", "y1", kind="tag"),
    T("punctuation: word with the apostrophe", "mary's", "y1", kind="tag"),
    T("punctuation around words: full stop after the word", "heron.", "d1", kind="description", other="heron."),
    T("punctuation around words: comma between two words", "Zinnia, Garden", "z1", kind="tag",
      other="zinnia, garden"),
    T("punctuation around words: quotation marks", '"zinnia"', "z1 z2", kind="tag", other='"zinnia"'),
    T("LIKE: percent is plain text", "50%", "l1", kind="tag"),
    T("LIKE: a lone percent", "%", "l1", kind="tag"),
    T("LIKE: underscore is plain text", "kiln_works", "l3", kind="tag"),
    T("LIKE: a lone underscore", "_", "k1 sk2 g6 l3", matched={"k1": ["file_name"], "sk2": ["file_name"],
                                                            "g6": ["file_name"], "l3": ["tag"]}),
    T("Hebrew tag", "מגדלור", "h1", kind="tag", other="מגדלור"),
    T("Hebrew tag, written with vowel points", "מִגְדָּלוֹר", "h1", kind="tag", other="מגדלור"),
    T("Hebrew file name", "מפרץ", "h2", kind="file_name", other="מפרץ"),
    T("no photo has this word", "qwertyzz", ""),
    # ======== hidden originals, missing files, several locations ========
    T("hidden original: only the edit is found", "obsidian", "ov", kind="tag"),
    S("hidden original: admin with versions all finds both", q("obsidian", filter={"versions": "all"}), "ov oh",
      kind="tag", user="root", other="obsidian"),
    S("hidden original: a member may not use versions all", q("obsidian", filter={"versions": "all"}), http=403),
    T("missing file: not found", "basalt", ""),
    S("missing file: found with missing true", q("basalt", filter={"missing": True}), "ms", kind="tag",
      other="basalt"),
    T("file in an [Originals] folder is never matched by name", "ghostwave", ""),
    T("one photo with two locations is found once (first folder)", "dune", "dup dup2", kind="file_name"),
    T("one photo with two locations is found once (second folder)", "reef", "dup", kind="file_name"),
    S("location in another folder: filter is by the file's folder", q("dune", filter={"folder_id": "@folder:Reef Walk"}),
      "dup", kind="file_name", other="dune"),
    S("location in another folder: other folder gives nothing", q("dune", filter={"folder_id": "@folder:Marsh Walk"}),
      "", other="dune"),
    # ======== meaning and text together ("glacier") ========
    M("glacier: ranking by score", "glacier", "g1 g2 g3 g4 g6 g5", ordered=True,
      matched={"g1": ["meaning", "tag"], "g2": ["tag"], "g3": ["place"], "g4": ["meaning"],
               "g6": ["file_name"], "g5": ["meaning"]}),
    M("glacier: limit 3", "glacier", "g1 g2 g3", total=6, ordered=True, req={"limit": 3}),
    M("glacier: limit 3, newest first", "glacier", "g3 g2 g1", total=6, ordered=True,
      req={"limit": 3, "sort": "taken_desc"}),
    M("glacier: oldest first", "glacier", "g1 g2 g3 g4 g5 g6", ordered=True, req={"sort": "taken_asc"}),
    M("glacier: newest first", "glacier", "g6 g5 g4 g3 g2 g1", ordered=True, req={"sort": "taken_desc"}),
    # ======== amber: the same keyword with each filter ========
    amber("amber: no filter, best first", {}, AMBER_BEST, ordered=True, weak=1, matched={
        k: AMBER_KINDS.get(k, ["tag"]) for k in words(AMBER_BEST)}),
    amber("amber: empty filter is the whole library", {}, AMBER_BEST, weak=1),
    S("amber: include_weak adds the 0.09 photo (undated, last)", q("amber", include_weak=True), AMBER_BEST + " a12",
      status="used", other="amber", ordered=True),
    amber("amber: no-op filter include_subfolders", {"include_subfolders": True}, AMBER_BEST, weak=1),
    amber("amber: no-op filter favourite false, undated false", {"favourite": False, "undated": False}, AMBER_BEST,
          weak=1),
    amber("amber: no-op filter person_any empty", {"person_any": []}, AMBER_BEST, weak=1),
    amber("amber: no-op filter versions latest, missing false", {"versions": "latest", "missing": False}, AMBER_BEST,
          weak=1),
    amber("folder with subfolders", {"folder_id": "@folder:Harbour Days"}, "a02 a01 a11 a03", ordered=True),
    amber("folder without subfolders", {"folder_id": "@folder:Harbour Days", "include_subfolders": False}, "a01 a11"),
    amber("subfolder", {"folder_id": "@folder:Harbour Days/Day One"}, "a02 a03"),
    amber("subfolder without subfolders", {"folder_id": "@folder:Harbour Days/Day One", "include_subfolders": False},
          "a02 a03"),
    amber("other folder (missing photo not counted)", {"folder_id": "@folder:Quarry Trip"}, "a04 a05 a06 a07"),
    amber("third folder", {"folder_id": "@folder:Marsh Walk"}, "a08 a09 a10"),
    amber("set 1", {"set_id": "@set:S1"}, "a01 a02 a04"),
    amber("set 2", {"set_id": "@set:S2"}, "a05 a07 a10"),
    amber("person Orla", {"person_ids": ["@person:Orla Fenwick"]}, "a01 a02 a06"),
    amber("person Piers", {"person_ids": ["@person:Piers Calder"]}, "a02 a03 a11"),
    amber("two people together", {"person_ids": ["@person:Orla Fenwick", "@person:Piers Calder"]}, "a02"),
    amber("person_any: Orla or Wren", {"person_any": [["@person:Orla Fenwick", "@person:Wren Calder"]]}, "a01 a02 a06"),
    amber("person_any: Piers and Orla", {"person_any": [["@person:Piers Calder"], ["@person:Orla Fenwick"]]}, "a02"),
    amber("face group 1", {"face_cluster_id": "@cluster:C1"}, "a04 a05"),
    amber("face group 2", {"face_cluster_id": "@cluster:C2"}, "a08 a10"),
    amber("from a date", {"taken_from": "2019-01-01"}, "a03 a04 a05 a06 a08 a11"),
    amber("until a date", {"taken_to": "2018-12-31"}, "a01 a02 a10"),
    amber("between two dates, both inclusive", {"taken_from": "2019-01-20", "taken_to": "2019-06-15"}, "a03 a04"),
    amber("undated (the weak photo is undated too)", {"undated": True}, "a07 a09", weak=1),
    amber("rating 3 or more", {"min_rating": 3}, "a01 a02 a03 a06"),
    amber("rating 5", {"min_rating": 5}, "a01 a06"),
    amber("favourite", {"favourite": True}, "a01 a03 a05"),
    amber("favourite and rating 4", {"favourite": True, "min_rating": 4}, "a01 a03"),
    amber("tag filter", {"tag_ids": ["@tag:Dusk Light"]}, "a02 a06 a10"),
    amber("place Ashmere with the place inside it", {"place_id": "@place:Ashmere"}, "a01 a08"),
    amber("place Cinder Bay", {"place_id": "@place:Cinder Bay"}, "a01"),
    amber("versions all (admin): the hidden original too", {"versions": "all"}, "a01 a02 a03 a04 a05 a06 a07 a08 a09 a10 a11 a13",
          user="root", weak=1),
    amber("missing only", {"missing": True}, "a14"),
    amber("folder and rating", {"folder_id": "@folder:Harbour Days", "min_rating": 4}, "a01 a03"),
    amber("folder and favourite", {"folder_id": "@folder:Quarry Trip", "favourite": True}, "a05"),
    amber("set and undated", {"set_id": "@set:S2", "undated": True}, "a07"),
    amber("person and date", {"person_ids": ["@person:Orla Fenwick"], "taken_from": "2019-01-01"}, "a06"),
    amber("face group and favourite", {"face_cluster_id": "@cluster:C1", "favourite": True}, "a05"),
    amber("folder, person and date", {"folder_id": "@folder:Harbour Days", "person_ids": ["@person:Piers Calder"],
                                      "taken_from": "2019-01-01"}, "a03 a11"),
    amber("folder and set", {"folder_id": "@folder:Quarry Trip", "set_id": "@set:S1"}, "a04"),
    amber("tag and person", {"tag_ids": ["@tag:Dusk Light"], "person_ids": ["@person:Orla Fenwick"]}, "a02 a06"),
    amber("tag and folder", {"tag_ids": ["@tag:Dusk Light"], "folder_id": "@folder:Marsh Walk"}, "a10"),
    amber("conditions that exclude each other", {"set_id": "@set:S1", "folder_id": "@folder:Marsh Walk"}, ""),
    S("amber: unknown set is 404", q("amber", filter={"set_id": 999999}), http=404),
    S("amber: unknown face group is 404", q("amber", filter={"face_cluster_id": 999999}), http=404),
    S("amber: versions all is for the admin", q("amber", filter={"versions": "all"}), http=403),
    # ======== sorts and limits with undated photos ========
    M("sort: newest first, undated last by ID", "amber", "a11 a08 a06 a05 a04 a03 a02 a01 a10 a09 a07", ordered=True,
      weak=1, req={"sort": "taken_desc"}),
    M("sort: oldest first, undated last by ID", "amber", "a10 a01 a02 a03 a04 a05 a06 a08 a11 a07 a09", ordered=True,
      weak=1, req={"sort": "taken_asc"}),
    M("sort: newest first with the weak photo", "amber", "a11 a08 a06 a05 a04 a03 a02 a01 a10 a12 a09 a07", ordered=True,
      req={"sort": "taken_desc", "include_weak": True}),
    M("limit 1: the best", "amber", "a06", total=11, weak=1, req={"limit": 1}),
    M("limit 4: best four", "amber", "a06 a10 a08 a07", total=11, weak=1, ordered=True, req={"limit": 4}),
    M("limit 4: best four, oldest first", "amber", "a10 a06 a08 a07", total=11, weak=1, ordered=True,
      req={"limit": 4, "sort": "taken_asc"}),
    M("limit 4: best four, newest first", "amber", "a08 a06 a10 a07", total=11, weak=1, ordered=True,
      req={"limit": 4, "sort": "taken_desc"}),
    M("limit 500", "amber", AMBER_BEST, weak=1, ordered=True, req={"limit": 500}),
    M("limit 11 is all", "amber", AMBER_BEST, weak=1, ordered=True, req={"limit": 11}),
    # ======== bad requests ========
    S("empty query", {"query": ""}, http=422),
    S("blank query", {"query": "   "}, http=422),
    S("query of 301 characters", {"query": "x" * 301}, http=422),
    S("limit 0", q("amber", limit=0), http=422),
    S("limit 501", q("amber", limit=501), http=422),
    S("unknown sort", q("amber", sort="name"), http=422),
    S("unknown filter key", q("amber", filter={"folder": 1}), http=422),
    # ======== people ========
    N("one person", "orla", ORLA10 + " nl1", ordered=True, people=("orla",), total=11,
      matched={"nl1": ["tag"], **{k: ["person"] for k in words(ORLA10)}},
      persons=(("Orla Fenwick",),), person_counts=(1,)),
    N("one person: capitals and spaces", " ORLA ", ORLA10 + " nl1", ordered=True, people=("orla",)),
    N("one person: full name, the tag does not hold both words", "Orla Fenwick", ORLA10, ordered=True,
      people=("orla fenwick",)),
    N("one person: surname only", "fenwick", ORLA10, ordered=True, people=("fenwick",)),
    N("one person: limit 1 reads the names, total is a minimum", "orla", "ow1", total=10, minimum=True,
      people=("orla",), req={"limit": 1}),
    N("one person: limit 3", "orla", "ow1 op2 a06", total=11, ordered=True, people=("orla",), req={"limit": 3}),
    N("one person: newest first, the tag photo among them", "orla", "ow1 op2 a06 nl1 o3 a02 a01 o2 op1 o1 m1",
      total=11, ordered=True, people=("orla",), req={"sort": "taken_desc"}),
    N("one person: oldest first", "orla", "m1 o1 op1 o2 a01 a02 o3 nl1 a06 op2 ow1", total=11, ordered=True,
      people=("orla",), req={"sort": "taken_asc"}),
    N("another person", "piers", "a11 op2 a03 a02 op1 p1", ordered=True, people=("piers",)),
    N("a person in three photos", "wren", "ow1 w2 w1", ordered=True, people=("wren",)),
    N("a name that fits two people", "calder", "ow1 a11 w2 op2 a03 a02 op1 p1 w1", ordered=True,
      people=("calder",), person_counts=(2,), persons=(("Piers Calder", "Wren Calder"),)),
    N("a name that fits two people, limit 4", "calder", "ow1 a11 w2 op2", total=9, ordered=True, people=("calder",),
      req={"limit": 4}),
    N("a full name picks one of them", "wren calder", "ow1 w2 w1", ordered=True, people=("wren calder",)),
    N("two people together", "orla and piers", "op2 a02 op1", ordered=True, people=("orla", "piers")),
    N("two people, comma", "Orla, Piers", "op2 a02 op1", ordered=True, people=("orla", "piers")),
    N("two people, other order and ampersand", "piers & orla", "op2 a02 op1", ordered=True, people=("piers", "orla")),
    N("two other people together", "orla and wren", "ow1", people=("orla", "wren")),
    N("three people never together", "orla piers wren", "", people=("orla", "piers", "wren")),
    N("people never together (a suggested face does not count)", "piers and nell", "", people=("piers", "nell")),
    N("a person whose only other face is suggested", "nell", "n1", people=("nell",)),
    S("a person with only suggested faces is not a name", q("quin"), "", other="quin"),
    N("merged person: old first name", "orly", ORLA10, ordered=True, people=("orly",), persons=(("Orla Fenwick",),),
      person_counts=(1,)),
    N("merged person: old surname", "fenn", ORLA10, ordered=True, people=("fenn",)),
    N("merged person: old and new name count once", "orla orly", ORLA10, ordered=True, people=("orla",)),
    N("filter keeps suggested faces out of the name", "orla", "ow1 op2 a06 o3 a02 a01 o2 op1 o1 m1", ordered=True,
      people=("orla",), req={"filter": {"person_ids": ["@person:Orla Fenwick"], "include_suggested_people": True}}),
    N("name with filter: nobody else", "nell", "n1", people=("nell",),
      req={"filter": {"person_ids": ["@person:Nell Voss"], "include_suggested_people": True}}),
    N("person and folder", "orla", "a02 a01", ordered=True, people=("orla",),
      req={"filter": {"folder_id": "@folder:Harbour Days"}}),
    N("person and set", "orla", "a02 a01", ordered=True, people=("orla",), req={"filter": {"set_id": "@set:S1"}}),
    N("person and date", "orla", "ow1 op2 a06 nl1", ordered=True, people=("orla",),
      req={"filter": {"taken_from": "2020-01-01"}}),
    N("person and rating", "orla", "a06 a01", ordered=True, people=("orla",), req={"filter": {"min_rating": 5}}),
    N("person and favourite", "orla", "a01", people=("orla",), req={"filter": {"favourite": True}}),
    N("person and face group", "orla", "", people=("orla",), req={"filter": {"face_cluster_id": "@cluster:C1"}}),
    N("person and undated", "orla", "", people=("orla",), req={"filter": {"undated": True}}),
    S("person: hidden original of the person, admin with versions all",
      q("orla", filter={"versions": "all"}), "ow1 op2 a06 o3 a02 a01 oh o2 op1 o1 m1 nl1", status="not_needed",
      other="", ordered=True, people=("orla",), user="root"),
    N("Hebrew name", "נועם", "hp2 hp1", ordered=True, people=("נועם",), persons=((sw.NOAM,),)),
    N("Hebrew name with the prefix 'and'", "ונועם", "hp2 hp1", ordered=True, people=("נועם",)),
    N("Hebrew full name", "נועם לוי", "hp2 hp1", ordered=True, people=("נועם לוי",)),
    N("Hebrew second name", "מיכל", "hp2", people=("מיכל",)),
    N("Hebrew two names with the prefix", "נועם ומיכל", "hp2", people=("נועם", "מיכל")),
    # person plus a word
    M("person and word: text, tag of another photo, then meaning", "orla lantern", "o2 nl1 o3 op2", ordered=True,
      weak=1, people=("orla",), other="lantern",
      matched={"o2": ["person", "tag"], "nl1": ["tag"], "o3": ["meaning", "person"], "op2": ["meaning", "person"]}),
    M("person and word: include_weak", "orla lantern", "o2 nl1 o3 op2 ow1", ordered=True, people=("orla",),
      other="lantern", req={"include_weak": True}),
    M("person and word: limit 2", "orla lantern", "o2 nl1", total=4, weak=1, ordered=True, people=("orla",),
      other="lantern", req={"limit": 2}),
    T("person and word: nothing matches, worker offline", "orla zinnia", "", people=("orla",), other="zinnia"),
    M("person and word: tag and meaning of Piers", "piers amber", "a02 a11 a03", ordered=True, people=("piers",),
      other="amber", matched={"a02": ["person", "tag"], "a11": ["person", "tag"], "a03": ["meaning", "person"]}),
    M("person and word: Orla and amber", "orla amber", "a06 a02 a01", ordered=True, people=("orla",), other="amber",
      matched={"a06": ["meaning", "person", "tag"], "a02": ["person", "tag"], "a01": ["person", "tag"]}),
    M("two people and a word", "orla and piers amber", "a02", people=("orla", "piers"), other="amber"),
    # ======== states of the worker and the model ========
    T("worker too slow: timeout, text still found", "zinnia", "z1 z2", kind="tag", state="worker_slow", status="timeout"),
    T("worker not seen for 5 minutes: offline", "zinnia", "z1 z2", kind="tag", state="worker_stale"),
    T("worker that cannot embed text: offline", "zinnia", "z1 z2", kind="tag", state="worker_cannot_embed"),
    T("no embedding model: not ready", "zinnia", "z1 z2", kind="tag", state="model_off", status="not_ready"),
    S("worker slow, but the word is cached: used at once", q("fossils"), "f1 f2 f3", status="used", other="fossils",
      weak=2, state="worker_slow", ordered=True),
    S("meaning word and no model: nothing found, nothing weak", q("fossils"), "", status="not_ready",
      other="fossils", state="model_off"),
    S("person and word, worker too slow", q("orla zinnia"), "", status="timeout", people=("orla",), other="zinnia",
      state="worker_slow"),
    S("person and a meaning word, no model", q("orla lantern"), "o2 nl1", status="not_ready", people=("orla",),
      other="lantern", state="model_off", ordered=True),
    S("only names, no model: still not_needed", q("orla and piers"), "op2 a02 op1", status="not_needed", other="",
      people=("orla", "piers"), state="model_off", ordered=True),
]
# the fixed rows above are the product's contract; see the module docstring before touching one


# Rows that fail because of a product bug (reported to the user, never skipped or loosened). The fault
# self-check below tolerates exactly these rows failing without any fault and no others.
KNOWN_BUGS: set[str] = set()


def _names(s: S) -> list[str]:
    return s.found.split()


def _default_other(query: str) -> str:
    assert query.isascii(), "give other= for a query with non-ASCII letters"
    return query.lower().strip(" ")


@contextlib.asynccontextmanager
async def state(engine, users, name):
    """Put the worker or the model into a state for one request, and put it back."""
    if name is None:
        yield
        return
    old_wait = search_module._WAIT_SECONDS
    try:
        if name in ("worker_slow", "worker_stale", "worker_cannot_embed"):
            seen = "now() - interval '5 minutes'" if name == "worker_stale" else "now()"
            types = "ARRAY['detect_faces']" if name == "worker_cannot_embed" else "ARRAY['embed_text']"
            async with engine.begin() as conn:
                await conn.execute(text(
                    f"INSERT INTO workers (name, token_hash, last_seen_at, job_types, created_by)"
                    f" VALUES ('pc', :h, {seen}, {types}, :u)"), {"h": b"\3" * 32, "u": users["root"][0]})
            search_module._WAIT_SECONDS = 0.3
        elif name == "model_off":
            async with engine.begin() as conn:
                await conn.execute(text("UPDATE ai_models SET is_active = false WHERE kind = 'embedding'"))
        else:
            raise AssertionError(name)
        yield
    finally:
        search_module._WAIT_SECONDS = old_wait
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM jobs WHERE job_type = 'embed_text'"))
            await conn.execute(text("DELETE FROM workers"))
            await conn.execute(text("UPDATE ai_models SET is_active = true WHERE kind = 'embedding'"))


def _describe(world, items) -> list[str]:
    return [world.paths.get(i["asset"]["id"], f"asset#{i['asset']['id']}") for i in items]


async def run(client, users, engine, world, sc: S) -> list[str]:
    """Run one row; the list of what is wrong (empty if it holds)."""
    body = resolve(sc.body, world)
    async with state(engine, users, sc.state):
        r = await client.post("/search", headers=users[sc.user][1], json=body)
    if r.status_code != sc.http:
        return [f"HTTP {r.status_code}, wanted {sc.http}: {r.text[:200]}"]
    if sc.http != 200:
        return []
    j = r.json()
    bad: list[str] = []
    got = _describe(world, j["items"])
    want = [world.path(k) for k in _names(sc)]
    if len(set(got)) != len(got):
        bad.append(f"a photo is listed twice: {got}")
    missing, extra = [p for p in want if p not in got], [p for p in got if p not in want]
    if missing or extra:
        bad.append(f"missing files {missing}; extra files {extra}")
    elif sc.ordered and got != want:
        bad.append(f"wrong order: got {got}, wanted {want}")
    total = len(want) if sc.total is None else sc.total
    for field, have, need in (
        ("total", j["total"], total), ("total_is_minimum", j["total_is_minimum"], sc.minimum),
        ("weak_count", j["weak_count"], sc.weak), ("semantic_status", j["semantic_status"], sc.status),
        ("people", tuple(p["text"] for p in j["people"]), sc.people),
        ("other_words", j["other_words"], sc.other if sc.other is not None else _default_other(body["query"])),
    ):
        if have != need:
            bad.append(f"{field} is {have!r}, wanted {need!r}")
    if sc.persons is not None:
        have = tuple(tuple(x["name"] for x in p["persons"]) for p in j["people"])
        if have != sc.persons:
            bad.append(f"persons are {have!r}, wanted {sc.persons!r}")
    if sc.person_counts is not None:
        have = tuple(p["person_count"] for p in j["people"])
        if have != sc.person_counts:
            bad.append(f"person_count is {have!r}, wanted {sc.person_counts!r}")
    if sc.kind or sc.matched:
        wanted_kinds = {k: sorted(v) for k, v in (sc.matched or {}).items()}
        for key in _names(sc):
            wanted_kinds.setdefault(key, [sc.kind] if sc.kind else None)
        for item in j["items"]:
            path = world.paths.get(item["asset"]["id"])
            key = next((k for k in _names(sc) if world.path(k) == path), None)
            if key and wanted_kinds.get(key) is not None and sorted(item["matched"]) != sorted(wanted_kinds[key]):
                bad.append(f"{path}: matched {sorted(item['matched'])}, wanted {sorted(wanted_kinds[key])}")
    return bad


async def run_all(client, users, engine, world, scenarios=None) -> dict[str, list[str]]:
    out = {}
    for sc in scenarios or SCENARIOS:
        problems = await run(client, users, engine, world, sc)
        if problems:
            out[sc.name] = problems
    return out


def test_scenario_names_are_unique():
    names = [s.name for s in SCENARIOS]
    assert len(names) == len(set(names)), sorted({n for n in names if names.count(n) > 1})


def test_the_library_is_what_the_table_says(lib):
    assert len(lib.ids) == len(sw.PHOTOS) and 40 <= len(lib.ids) <= 90
    assert len(set(lib.paths.values())) == len(lib.paths)  # every main file has its own path


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda s: s.name)
async def test_scenario(sc, client, users, engine, lib):
    problems = await run(client, users, engine, lib, sc)
    assert not problems, f"{sc.name}\nrequest: {sc.body}\n" + "\n".join(problems)


# ---- the same results for every user ----

SHARED = ["fossils: strong only, weak ones counted", "tag: two words, extra spaces around",
          "glacier: ranking by score", "amber: no filter, best first", "one person", "two people together",
          "person and word: text, tag of another photo, then meaning", "amber + folder with subfolders",
          "Hebrew name", "hidden original: only the edit is found"]


# not cy: test_accounts.py changes cy's password, which ends cy's session (the users fixture is shared)
@pytest.mark.parametrize("user", ["ann", "bob", "root"])
async def test_members_and_admin_get_the_same(user, client, users, engine, lib):
    rows = [dataclasses.replace(s, user=user) for s in SCENARIOS if s.name in SHARED]
    assert len(rows) == len(SHARED)
    failing = await run_all(client, users, engine, lib, rows)
    assert not failing, failing


# ---- names only: the same photos through queryAssets person_any ----

@pytest.mark.parametrize("query", ["orla", "piers", "calder", "orla and piers", "orly", "wren", "נועם", "נועם ומיכל"])
async def test_names_only_through_query_assets_gives_the_same_files(query, client, users, lib):
    h = users["ann"][1]
    r = (await client.post("/search", headers=h, json={"query": query, "limit": 500})).json()
    assert r["semantic_status"] == "not_needed" and r["other_words"] == ""
    shown = [i["asset"]["id"] for i in r["items"] if "person" in i["matched"]]  # group 1 (group 2 has no face)
    entries = [[p["id"] for p in entry["persons"]] for entry in r["people"]]
    page = await client.post("/assets/query", headers=h, json={"filter": {"person_any": entries}, "limit": 500})
    assert page.status_code == 200, page.text
    listed = [i["id"] for i in page.json()["items"]]
    want, have = [lib.paths[i] for i in shown], [lib.paths[i] for i in listed]
    assert have == want, f"search {want}\nqueryAssets {have}"
    assert want, query


# ---- the library changes ----

async def one(client, users, engine, lib, sc):
    problems = await run(client, users, engine, lib, sc)
    assert not problems, f"{sc.name}\n" + "\n".join(problems)


async def test_a_new_tag_appears_and_leaves(client, users, engine, lib):
    mv = lib.ids["mv1"]
    gone = T("no tag yet", "quokka", "")
    here = T("tagged", "quokka", "mv1", kind="tag")
    await one(client, users, engine, lib, gone)
    async with engine.begin() as conn:
        t = (await conn.execute(text("INSERT INTO tags (name) VALUES ('Quokka Crew') RETURNING id"))).scalar_one()
        await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (:a, :t, 'rule', 'auto')"),
                           {"a": mv, "t": t})
    try:
        await one(client, users, engine, lib, here)
        await one(client, users, engine, lib, S("tag as a filter", q("quokka", filter={"tag_ids": [t]}), "mv1", kind="tag"))
        async with engine.begin() as conn:  # a person rejects it
            await conn.execute(text("UPDATE asset_tags SET source = 'human', status = 'rejected', decided_by = :u,"
                                    " decided_at = now() WHERE asset_id = :a AND tag_id = :t"), {"a": mv, "t": t, "u": lib.ann})
        await one(client, users, engine, lib, dataclasses.replace(gone, name="tag rejected"))
        async with engine.begin() as conn:  # and confirms it again
            await conn.execute(text("SET LOCAL session_replication_role = replica"))
            await conn.execute(text("UPDATE asset_tags SET status = 'confirmed' WHERE asset_id = :a AND tag_id = :t"),
                               {"a": mv, "t": t})
        await one(client, users, engine, lib, dataclasses.replace(here, name="tag confirmed again"))
        async with engine.begin() as conn:  # the file goes missing
            await conn.execute(text("UPDATE asset_files SET status = 'missing', missing_since = now() WHERE asset_id = :a"),
                               {"a": mv})
        await one(client, users, engine, lib, dataclasses.replace(gone, name="file missing"))
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE asset_files SET status = 'present', missing_since = NULL WHERE asset_id = :a"),
                               {"a": mv})
        await one(client, users, engine, lib, dataclasses.replace(here, name="file back"))
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL session_replication_role = replica"))
            await conn.execute(text("DELETE FROM asset_tags WHERE tag_id = :t"), {"t": t})
            await conn.execute(text("DELETE FROM tags WHERE id = :t"), {"t": t})
            await conn.execute(text("UPDATE asset_files SET status = 'present', missing_since = NULL WHERE asset_id = :a"),
                               {"a": mv})
    await one(client, users, engine, lib, dataclasses.replace(gone, name="tag deleted"))


async def test_a_confirmed_face_appears_and_leaves(client, users, engine, lib):
    before = N("Wren before", "wren", "ow1 w2 w1", ordered=True, people=("wren",))
    after = N("Wren with one more photo", "wren", "ow1 w2 mv1 w1", ordered=True, people=("wren",))
    await one(client, users, engine, lib, before)
    face = await make_face(engine, lib.ids["mv1"], lib.face_model, unit(512, (500, 1.0)), person=lib.persons[sw.WREN],
                           status="confirmed", user_id=lib.ann)
    try:
        await one(client, users, engine, lib, after)
        async with engine.begin() as conn:  # a suggestion is not a name
            await conn.execute(text("SET LOCAL session_replication_role = replica"))
            await conn.execute(text("UPDATE faces SET person_status = 'suggested', decided_by = NULL, decided_at = NULL,"
                                    " match_score = 0.9 WHERE id = :f"), {"f": face})
        await one(client, users, engine, lib, dataclasses.replace(before, name="Wren, face only suggested"))
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL session_replication_role = replica"))
            await conn.execute(text("DELETE FROM faces WHERE id = :f"), {"f": face})
    await one(client, users, engine, lib, dataclasses.replace(before, name="Wren, face removed"))


async def test_a_renamed_person_follows_the_new_name(client, users, engine, lib):
    wren = lib.persons[sw.WREN]
    old = N("old name", "wren", "ow1 w2 w1", ordered=True, people=("wren",))
    new = N("new name", "tove", "ow1 w2 w1", ordered=True, people=("tove",))
    nothing = T("old name no longer known", "wren", "")
    both = N("surname unchanged", "calder", "ow1 a11 w2 op2 a03 a02 op1 p1 w1", ordered=True, people=("calder",),
             persons=(("Piers Calder", "Tove Calder"),))
    await one(client, users, engine, lib, old)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE persons SET name = 'Tove Calder' WHERE id = :p"), {"p": wren})
    try:
        await one(client, users, engine, lib, new)
        await one(client, users, engine, lib, nothing)
        await one(client, users, engine, lib, both)
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE persons SET name = :n WHERE id = :p"), {"n": sw.WREN, "p": wren})
    await one(client, users, engine, lib, dataclasses.replace(old, name="name back"))
    await one(client, users, engine, lib, dataclasses.replace(nothing, name="new name gone", body=q("tove")))


async def test_a_new_embedding_appears_and_leaves(client, users, engine, lib):
    mv = lib.ids["mv1"]
    plain = M("without the embedding", "fossils", "f1 f2 f3", ordered=True, weak=2, other="fossils")
    more = M("with a 0.5 photo", "fossils", "f1 mv1 f2 f3", ordered=True, weak=2, other="fossils")
    await one(client, users, engine, lib, plain)
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO asset_embeddings (asset_id, model_id, embedding)"
                                " VALUES (:a, :m, CAST(:e AS vector))"),
                           {"a": mv, "m": lib.embed_model, "e": sw.lit(sw.vector({"fossils": .5}, 400))})
    try:
        await one(client, users, engine, lib, more)
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM asset_embeddings WHERE asset_id = :a"), {"a": mv})
    await one(client, users, engine, lib, dataclasses.replace(plain, name="embedding deleted"))


async def test_a_moved_file_leaves_and_arrives(client, users, engine, lib):
    mv = lib.ids["mv1"]
    word = T("nothing in the new folder yet", "tidepool", "")
    arrived = T("moved into Tidepool", "tidepool", "mv1", kind="file_name")
    in_old = S("old folder filter", q("tidepool", filter={"folder_id": "@folder:Loose Shots"}), "", other="tidepool")
    await one(client, users, engine, lib, word)
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        new = (await conn.execute(text("INSERT INTO folders (parent_id, parent_path, name) VALUES (:r, '', 'Tidepool')"
                                       " RETURNING id"), {"r": root})).scalar_one()
        await conn.execute(text("UPDATE asset_files SET folder_id = :f, folder_path = 'Tidepool' WHERE asset_id = :a"),
                           {"f": new, "a": mv})
    lib.folders["Tidepool"] = new
    try:
        await one(client, users, engine, lib, arrived)
        await one(client, users, engine, lib, S("new folder filter", q("tidepool", filter={"folder_id": new}), "mv1",
                                               kind="file_name", other="tidepool"))
        await one(client, users, engine, lib, in_old)
        await one(client, users, engine, lib, M("others unaffected by the move", "fossils", "f1 f2 f3", weak=2, ordered=True))
    finally:
        async with engine.begin() as conn:
            lose = (await conn.execute(text("SELECT id FROM folders WHERE relative_path = 'Loose Shots'"))).scalar_one()
            await conn.execute(text("UPDATE asset_files SET folder_id = :f, folder_path = 'Loose Shots' WHERE asset_id = :a"),
                               {"f": lose, "a": mv})
            await conn.execute(text("DELETE FROM folders WHERE id = :f"), {"f": new})
        lib.folders.pop("Tidepool", None)
    await one(client, users, engine, lib, dataclasses.replace(word, name="moved back"))


# ---- jobs of other kinds change nothing ----

async def test_unrelated_jobs_do_not_change_results(client, users, engine, lib):
    names = ["fossils: strong only, weak ones counted", "one person", "amber: no filter, best first",
             "person and word: text, tag of another photo, then meaning", "tag: zinnia", "glacier: ranking by score"]
    rows = [s for s in SCENARIOS if s.name in names]
    assert len(rows) == len(names)
    async with engine.begin() as conn:
        await enqueue(conn, "suggest_people", f"asset:{lib.ids['a01']}", asset_id=lib.ids["a01"])
        await enqueue(conn, "suggest_people", f"person:{lib.persons[sw.ORLA]}", payload={"person_id": lib.persons[sw.ORLA]})
        await enqueue(conn, "cluster_faces", "library")
        await conn.execute(text("UPDATE jobs SET status = 'running', lease_token = gen_random_uuid(),"
                                " lease_expires_at = now() + interval '1 hour', started_at = now(), attempts = 1"
                                " WHERE job_type = 'cluster_faces'"))
    try:
        failing = await run_all(client, users, engine, lib, rows)
        assert not failing, failing
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM jobs"))


async def test_a_waiting_search_queues_one_job_for_the_other_words_only(client, users, engine, lib):
    old = search_module._WAIT_SECONDS
    search_module._WAIT_SECONDS = 0.2
    try:
        async with engine.begin() as conn:
            await conn.execute(text("INSERT INTO workers (name, token_hash, last_seen_at, job_types, created_by)"
                                    " VALUES ('pc', :h, now(), ARRAY['embed_text'], :u)"),
                               {"h": b"\4" * 32, "u": users["root"][0]})
        r = await client.post("/search", headers=users["ann"][1], json=q("Orla zinnia"))
        assert r.json()["semantic_status"] == "timeout"
        async with engine.connect() as conn:
            jobs = (await conn.execute(text("SELECT payload FROM jobs WHERE job_type = 'embed_text'"))).all()
        assert [j.payload for j in jobs] == [{"text": "zinnia"}]  # the name is never sent to the worker
    finally:
        search_module._WAIT_SECONDS = old
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM jobs WHERE job_type = 'embed_text'"))
            await conn.execute(text("DELETE FROM workers"))


# ---- the suite finds faults ----
# Each fault is put into the running code with monkeypatch (never into a file). Every row of
# SCENARIOS runs against it; the rows named here must fail, and the library must pass without a fault.

def _patched_where(monkeypatch, edit):
    original = search_module.build_where

    async def build_where(conn, f, user, **kw):
        where, p = await original(conn, f, user, **kw)
        return edit(where), p

    monkeypatch.setattr(search_module, "build_where", build_where)


def _patched_flags(monkeypatch, edit):
    original = search_module._text_flags

    def flags(words_, params):
        return edit(original(words_, params), words_, params)

    monkeypatch.setattr(search_module, "_text_flags", flags)


def fault_cut_off_low(mp):
    mp.setattr(search_module, "_STRONG", 0.05)
    mp.setattr(search_module, "_WEAK", 0.04)


def fault_cut_off_high(mp):
    mp.setattr(search_module, "_STRONG", 0.15)
    mp.setattr(search_module, "_WEAK", 0.12)


def fault_weak_as_strong(mp):
    mp.setattr(search_module, "_WEAK", 0.10)


def fault_hidden_shown(mp):
    _patched_where(mp, lambda ws: [w.replace("NOT f.in_originals", "true") for w in ws])


def fault_missing_shown(mp):
    _patched_where(mp, lambda ws: [re.sub(r"\bf\.status = 'present'", "true", w) for w in ws])


def fault_filter_ignored(mp):
    _patched_where(mp, lambda ws: [])


def fault_set_filter_dropped(mp):
    _patched_where(mp, lambda ws: [w for w in ws if ":set_id" not in w])


def fault_person_filter_dropped(mp):
    _patched_where(mp, lambda ws: [w for w in ws if ":pg" not in w])


def fault_date_filter_dropped(mp):
    _patched_where(mp, lambda ws: [w for w in ws if "taken_from" not in w and "taken_to" not in w])


def fault_like_not_escaped(mp):
    def like_words(words_, expr, params):
        parts = []
        for i, word in enumerate(words_):
            params[f"w{i}"] = word
            parts.append(f"{expr} LIKE '%' || :w{i} || '%'")
        return "(" + " AND ".join(parts) + ")"

    mp.setattr(search_module, "_like_words", like_words)


def fault_description_not_searched(mp):
    _patched_flags(mp, lambda f, w, p: {k: v for k, v in f.items() if k != "description"})


def fault_parent_place_not_searched(mp):
    def edit(flags, words_, params):
        if "place" in flags:
            flags["place"] = ("a.place_id IN (SELECT pl.id FROM places pl WHERE "
                              + search_module._like_words(words_, "pl.search_key", params) + ")")
        return flags

    _patched_flags(mp, edit)


def fault_rejected_tags_count(mp):
    def edit(flags, w, p):
        flags["tag"] = flags["tag"].replace("xt.status <> 'rejected'", "true")
        return flags

    _patched_flags(mp, edit)


def fault_suggested_faces_count_as_text(mp):
    def edit(flags, w, p):
        flags["person"] = flags["person"].replace("fc.person_status = 'confirmed'", "true")
        return flags

    _patched_flags(mp, edit)


def fault_names_not_recognised(mp):
    async def recognise(conn, key):
        return [], key, {}

    mp.setattr(search_module, "_recognise", recognise)


def fault_date_sort_ignored(mp):
    async def by_date(conn, order, taken, sort):
        return order

    mp.setattr(search_module, "_by_date", by_date)


FAULTS = [
    ("cut-off lowered to 0.05 / 0.04", fault_cut_off_low,
     ["fossils: strong only, weak ones counted", "border 0.098: weak, only counted", "border 0.078: under both, never found"]),
    ("cut-off raised to 0.15 / 0.12", fault_cut_off_high,
     ["fossils: strong only, weak ones counted", "border 0.102: strong, listed"]),
    ("weak cut-off as strong as the strong one", fault_weak_as_strong,
     ["fossils: include_weak adds 0.098 and 0.082", "border 0.082: include_weak lists it"]),
    ("hidden originals shown", fault_hidden_shown,
     ["hidden original: only the edit is found", "amber: no filter, best first", "amber + folder with subfolders"]),
    ("missing files shown", fault_missing_shown,
     ["missing file: not found", "amber: no filter, best first", "amber + other folder (missing photo not counted)"]),
    ("filter ignored", fault_filter_ignored,
     ["amber + set 1", "amber + folder with subfolders", "amber + from a date", "amber + person Orla", "amber + favourite", "amber + face group 1",
      "hidden original: only the edit is found"]),
    ("set filter dropped", fault_set_filter_dropped, ["amber + set 1", "amber + set 2", "amber + folder and set", "person and set"]),
    ("person filter dropped", fault_person_filter_dropped,
     ["amber + person Orla", "amber + two people together", "amber + tag and person", "filter keeps suggested faces out of the name"]),
    ("date filter dropped", fault_date_filter_dropped,
     ["amber + from a date", "amber + until a date", "amber + between two dates, both inclusive", "person and date"]),
    ("LIKE characters not escaped", fault_like_not_escaped,
     ["LIKE: percent is plain text", "LIKE: underscore is plain text", "LIKE: a lone underscore"]),
    ("descriptions not searched", fault_description_not_searched, ["description: heron"]),
    ("a place does not find the photos below it", fault_parent_place_not_searched,
     ["parent place: finds photos in the place and below", "parent place: photo at the parent and photo in the child"]),
    ("rejected tags counted", fault_rejected_tags_count,
     ["rejected tag and description are not searched", "rejected: tag name with both words"]),
    ("suggested faces count as people in text", fault_suggested_faces_count_as_text,
     ["a person with only suggested faces is not a name"]),
    ("people's names not recognised", fault_names_not_recognised,
     ["one person", "two people together", "merged person: old first name", "Hebrew name"]),
    ("date sort ignored", fault_date_sort_ignored,
     ["sort: newest first, undated last by ID", "sort: oldest first, undated last by ID", "one person: newest first, the tag photo among them"]),
]


async def test_the_suite_detects_faults(client, users, engine, lib, monkeypatch, capsys):
    known = {s.name for s in SCENARIOS}
    assert all(n in known for _, _, rows in FAULTS for n in rows), "a fault names a row that does not exist"
    assert set(await run_all(client, users, engine, lib, [s for s in SCENARIOS if s.name in KNOWN_BUGS])) <= KNOWN_BUGS
    # Every row runs against every fault only when MM_SEARCH_FAULT_REPORT is set (about 4 minutes);
    # otherwise the rows that must fail run, so the check takes seconds.
    full = bool(os.environ.get("MM_SEARCH_FAULT_REPORT"))
    report = []
    for name, apply, must_fail in FAULTS:
        rows = SCENARIOS if full else [s for s in SCENARIOS if s.name in must_fail]
        with monkeypatch.context() as mp:
            apply(mp)
            failing = await run_all(client, users, engine, lib, rows)
        report.append(f"FAULT {name}: {len(failing)} of {len(rows)} rows fail")
        report.extend(f"    {row}" for row in failing)
        not_caught = [n for n in must_fail if n not in failing]
        assert not not_caught, f"fault '{name}' was not caught by {not_caught}"
    with capsys.disabled():
        print("\n" + "\n".join(report))
    # and the code is whole again
    assert set(await run_all(client, users, engine, lib, [s for s in SCENARIOS if s.name not in KNOWN_BUGS])) == set()



# ---- source scope (0021): files out of the scope of year folders are hidden, never deleted ----
#
# A year-folder source (first year 1997) with: 2015 (q_2015, q_both, v_2015), 2002-2003 (q_range),
# 1996-1998 (q_1996), Family (q_family, q_both's second file, v_family), and q_root directly in the
# source folder. "quillon" is in every file name; the scenarios use the plain search and the people list.

SCOPE_FILES = {  # key -> (folder, file name, type)
    "q_2015": ("2015", "quillon 2015.jpg", "image"), "q_range": ("2002-2003", "quillon range.jpg", "image"),
    "q_1996": ("1996-1998", "quillon 1996.jpg", "image"), "q_family": ("Family", "quillon family.jpg", "image"),
    "q_root": ("", "quillon root.jpg", "image"), "v_2015": ("2015", "quillon 2015.mp4", "video"),
    "v_family": ("Family", "quillon family.mp4", "video"),
}


async def _scope_set(engine, scope, first_year):
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE sources SET scope = :s, first_year = :y WHERE id = 1"),
                           {"s": scope, "y": first_year})


async def _quillon(client, users) -> tuple[int, list[str]]:
    r = await client.post("/search", headers=users["ann"][1], json={"query": "quillon", "limit": 500})
    assert r.status_code == 200, r.text
    j = r.json()
    return j["total"], sorted(i["asset"]["id"] for i in j["items"])


async def test_files_out_of_scope_are_hidden_and_come_back(client, users, engine, lib):
    from backend.api.tests.aihelp import make_person
    from backend.api.tests.test_assets import asset, folder
    from backend.api.tests.video_world import video_asset

    ids: dict[str, int] = {}
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        fids = {"": root}
        for name in ("2015", "2002-2003", "1996-1998", "Family"):
            fids[name] = await folder(conn, root, name)
        for key, (fold, name, kind) in SCOPE_FILES.items():
            make = video_asset if kind == "video" else asset
            ids[key], _ = await make(conn, fids[fold], name)
        ids["q_both"], _ = await asset(conn, fids["2015"], "quillon both.jpg")
        await conn.execute(text("INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
                                " SELECT :a, id, relative_path, 'quillon both copy.jpg', 100, 1 FROM folders WHERE id = :f"),
                           {"a": ids["q_both"], "f": fids["Family"]})
    person = await make_person(engine, "Scope Person", users["ann"][0])
    for key in ("q_2015", "q_family", "q_both", "q_1996"):
        await make_face(engine, ids[key], lib.face_model, unit(512, (400 + ids[key] % 100, 1.0)), person=person,
                        status="confirmed", user_id=users["ann"][0])
    every = sorted(ids.values())
    shown = sorted(ids[k] for k in ("q_2015", "q_range", "q_both", "v_2015"))

    async def person_count() -> int:
        r = await client.get("/people", headers=users["ann"][1], params={"limit": 200})
        assert r.status_code == 200, r.text
        return next(p["photo_count"] for p in r.json()["items"] if p["id"] == person)

    async def file_rows() -> int:
        async with engine.begin() as conn:
            return (await conn.execute(text("SELECT count(*) FROM asset_files WHERE status = 'present' AND asset_id = ANY(:a)"),
                                       {"a": every})).scalar_one()

    try:
        # scope everything: all 8 photos and videos are found; the person is on 4
        assert await _quillon(client, users) == (len(every), every)
        assert await person_count() == 4
        # year folders from 1997: 2015, 2002-2003 and q_both (its 2015 copy) stay; 5 are hidden
        await _scope_set(engine, "year_folders", 1997)
        assert await _quillon(client, users) == (4, shown)
        assert await person_count() == 2  # q_2015, q_both
        assert await file_rows() == 9  # nothing deleted, nothing marked missing
        # first year 2003: 2002-2003 starts in 2002, so it goes too
        await _scope_set(engine, "year_folders", 2003)
        assert await _quillon(client, users) == (3, sorted(ids[k] for k in ("q_2015", "q_both", "v_2015")))
        # first year 1996: 1996-1998 comes in
        await _scope_set(engine, "year_folders", 1996)
        assert await _quillon(client, users) == (5, sorted(ids[k] for k in ("q_2015", "q_range", "q_both", "v_2015", "q_1996")))
        assert await person_count() == 3
        # widened to everything: every one is back
        await _scope_set(engine, "everything", None)
        assert await _quillon(client, users) == (len(every), every)
        assert await person_count() == 4
    finally:
        await _scope_set(engine, "everything", None)
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL session_replication_role = replica"))
            for table in ("faces", "asset_files", "asset_dates", "asset_locations"):
                await conn.execute(text(f"DELETE FROM {table} WHERE asset_id = ANY(:a)"), {"a": every})
            await conn.execute(text("DELETE FROM assets WHERE id = ANY(:a)"), {"a": every})
            await conn.execute(text("DELETE FROM persons WHERE id = :p"), {"p": person})
            await conn.execute(text("DELETE FROM folders WHERE relative_path IN ('2015', '2002-2003', '1996-1998', 'Family')"))
