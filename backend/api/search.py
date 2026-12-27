"""Search by free text (words and meaning) and photos that look alike.

Text matching always runs. Meaning (SigLIP 2) is added when the query has an embedding, made by the
AI worker on the PC and kept in `query_embeddings`; `semantic_status` tells the client what
happened. The search never waits longer than 3 seconds for the worker and never fails because of it
(docs/architecture.md, "AI worker", "Search").
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Annotated, Literal

from fastapi import Query
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from backend.api import search_names as names
from backend.api.common import Body, PathId, hidden_asset
from backend.api.errors import ApiError
from backend.api.filters import (
    SUMMARY_COLUMNS,
    SUMMARY_JOIN,
    AssetFilter,
    _people_groups,
    build_where,
    people_with_videos,
    person_condition,
    summary_dict,
)
from backend.api.guard import Engine, User, new_router, role
from backend.core.jobs import enqueue
from backend.core.visibility import visible_file

router = new_router()

_WAIT_SECONDS = 3.0
_POLL_SECONDS = 0.1
_MAX_WORDS = 8
# Punctuation at the start or end of a word is not part of the word (apostrophes, geresh, % and _ stay).
_EDGE = ".,;:!?\"()[]{}“”„«»"


def _text_words(key: str) -> list[str]:
    """The words matched against tags, texts, places and names; edge punctuation removed.
    A word that becomes empty is dropped; if every word would be dropped the words stay as typed."""
    raw = key.split()
    kept = [w for w in (x.strip(_EDGE) for x in raw) if w]
    return (kept or raw)[:_MAX_WORDS]
_TEXT_CANDIDATES = 1000
_WEIGHTS = {"person": 2.0, "tag": 1.5, "place": 1.0, "description": 1.0, "file_name": 0.5}
_STRONG, _WEAK = 0.10, 0.08  # cut-off for a photo found only by meaning (siglip2-base-patch16-224 / fp32-1)
_MEANING_CANDIDATES = 1000  # the nearest photos looked at, whatever the limit
_DEFAULT_SCAN_LIMIT = 20_000  # hnsw.max_scan_tuples as installed
_EXACT_LIMIT = 5_000  # up to this many photos of the people are ranked by exact distance
_INDEX_SCAN_LIMIT = 40_000  # hnsw.max_scan_tuples for the people path (the default is 20,000)
_ACTIVE_EMBEDDING_MODEL = "(SELECT id FROM ai_models WHERE kind = 'embedding' AND is_active)"


class SearchBody(Body):
    query: Annotated[str, Field(min_length=1, max_length=300)]
    filter: AssetFilter = Field(default_factory=AssetFilter)
    limit: Annotated[int, Field(ge=1, le=500)] = 200
    include_weak: bool = False
    sort: Literal["best", "taken_desc", "taken_asc"] = "best"


def _like_words(words: list[str], expr: str, params: dict) -> str:
    """`expr` contains every word; the words are bind parameters with LIKE characters escaped."""
    parts = []
    for i, word in enumerate(words):
        params[f"w{i}"] = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        parts.append(f"{expr} LIKE '%' || :w{i} || '%'")
    return "(" + " AND ".join(parts) + ")"


def _text_flags(words: list[str], params: dict) -> dict[str, str]:
    flags = {
        "person": "(EXISTS (SELECT 1 FROM faces fc JOIN persons pe ON pe.id = fc.person_id"
        " WHERE fc.asset_id = a.id AND fc.person_status = 'confirmed' AND "
        + _like_words(words, "pe.search_key", params) + ")"
        # a video's people: confirmed or probable, not removed (docs/architecture.md, "People in videos")
        " OR (a.asset_type = 'video' AND EXISTS (SELECT 1 FROM video_people vp"
        " JOIN persons pv ON pv.id = vp.person_id WHERE vp.asset_id = a.id AND vp.status <> 'removed' AND "
        + _like_words(words, "pv.search_key", params) + ")))",
        "tag": "EXISTS (SELECT 1 FROM asset_tags xt JOIN tags t ON t.id = xt.tag_id"
        " WHERE xt.asset_id = a.id AND xt.status <> 'rejected' AND "
        + _like_words(words, "t.search_key", params) + ")",
        "description": "EXISTS (SELECT 1 FROM asset_descriptions d WHERE d.asset_id = a.id"
        " AND d.status <> 'rejected' AND " + _like_words(words, "mm_search_key(d.body)", params) + ")",
        "file_name": f"EXISTS (SELECT 1 FROM asset_files sf WHERE sf.asset_id = a.id AND {visible_file('sf')}"
        " AND " + _like_words(words, "mm_search_key(sf.relative_path)", params) + ")",
    }
    if sum(len(w) for w in words) >= 3:  # one or two letters would match every place
        flags["place"] = (
            "a.place_id IN (WITH RECURSIVE pt(id) AS (SELECT pl.id FROM places pl WHERE "
            + _like_words(words, "pl.search_key", params)
            + " UNION ALL SELECT c.id FROM places c JOIN pt ON c.parent_id = pt.id) SELECT id FROM pt)"
        )
    return flags


async def _text_matches(
    conn: AsyncConnection, words: list[str], where: list[str], p: dict
) -> dict[int, tuple[list[str], datetime | None]]:
    """Photo ID -> (what matched, taken_at), newest first."""
    params = dict(p)
    flags = _text_flags(words, params)
    selected = ", ".join(f"({sql}) AS m_{name}" for name, sql in flags.items())
    anything = " OR ".join(f"({sql})" for sql in flags.values())
    rows = (
        await conn.execute(
            text(
                f"SELECT a.id, a.taken_at, {selected} FROM assets a {SUMMARY_JOIN}"
                f" WHERE {' AND '.join(where) or 'true'} AND ({anything})"
                f" ORDER BY a.taken_at DESC NULLS LAST, a.id DESC LIMIT {_TEXT_CANDIDATES}"
            ),
            params,
        )
    ).mappings().all()
    return {r["id"]: ([n for n in flags if r[f"m_{n}"]], r["taken_at"]) for r in rows}


async def _set_vector_search(conn: AsyncConnection, max_scan: int | None = None) -> None:
    await conn.execute(text("SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true)"))
    await conn.execute(text("SELECT set_config('hnsw.ef_search', '100', true)"))
    if max_scan is not None:
        await conn.execute(text("SELECT set_config('hnsw.max_scan_tuples', :n, true)"), {"n": str(max_scan)})


async def _nearest(
    conn: AsyncConnection, where: list[str], p: dict, vector_sql: str, model_id: int, n: int, extra: dict,
    max_scan: int | None = None,
) -> list[tuple[int, float]]:
    """The `n` photos nearest to the vector `vector_sql` (a scalar sub-query), as (id, similarity)."""
    await _set_vector_search(conn, max_scan)
    rows = (
        await conn.execute(
            text(
                "SELECT a.id, 1 - (e.embedding::halfvec(768) <=> (" + vector_sql + ")::halfvec(768)) AS sim"
                " FROM asset_embeddings e JOIN assets a ON a.id = e.asset_id " + SUMMARY_JOIN
                + f" WHERE e.model_id = :model AND {' AND '.join(where) or 'true'}"
                " ORDER BY e.embedding::halfvec(768) <=> (" + vector_sql + ")::halfvec(768)"
                " LIMIT :n"
            ),
            {**p, **extra, "model": model_id, "n": n},
        )
    ).all()
    return [(r.id, float(r.sim)) for r in rows]


async def _summaries(conn: AsyncConnection, ids: list[int], uid: int) -> dict[int, dict]:
    if not ids:
        return {}
    rows = (
        await conn.execute(
            text(
                f"SELECT {SUMMARY_COLUMNS} FROM assets a {SUMMARY_JOIN}"
                " WHERE a.id = ANY(CAST(:ids AS bigint[]))"
            ),
            {"ids": ids, "uid": uid},
        )
    ).mappings().all()
    return {r["id"]: summary_dict(r) for r in rows}


async def _query_embedding_ready(engine: AsyncEngine, model_id: int, key: str) -> bool:
    """True if the query has an embedding; refreshes its `last_used_at` when older than a minute."""
    async with engine.begin() as conn:
        return (
            await conn.execute(
                text(
                    "UPDATE query_embeddings SET last_used_at = CASE"
                    " WHEN last_used_at < now() - interval '1 minute' THEN now() ELSE last_used_at END"
                    " WHERE model_id = :m AND query_key = :k RETURNING 1"
                ),
                {"m": model_id, "k": key},
            )
        ).first() is not None


async def _semantic_status(engine: AsyncEngine, user_id: int, key: str) -> tuple[str, int | None]:
    """(`semantic_status`, the model ID when the query can be searched by meaning)."""
    async with engine.connect() as conn:
        model_id = (await conn.execute(text(f"SELECT {_ACTIVE_EMBEDDING_MODEL}"))).scalar_one()
        if model_id is None or (
            await conn.execute(
                text("SELECT 1 FROM asset_embeddings WHERE model_id = :m LIMIT 1"), {"m": model_id}
            )
        ).first() is None:
            return "not_ready", None
        online = (
            await conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM workers WHERE revoked_at IS NULL"
                    " AND last_seen_at > now() - interval '60 seconds'"
                    " AND 'embed_text' = ANY(job_types))"
                )
            )
        ).scalar_one()
    if await _query_embedding_ready(engine, model_id, key):
        return "used", model_id
    if not online:
        return "worker_offline", None
    async with engine.begin() as conn:
        await enqueue(conn, "embed_text", key, payload={"text": key}, created_by=user_id)
    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline:
        await asyncio.sleep(_POLL_SECONDS)
        if await _query_embedding_ready(engine, model_id, key):
            return "used", model_id
    return "timeout", None


async def _recognise(
    conn: AsyncConnection, key: str
) -> tuple[list[names.Name], str, dict[int, str]]:
    """People's names in the key: (names, other_words, name of every person)."""
    tokens = names.tokenize(key, breaks=True)
    wanted = names.lookup_words(tokens)
    if not wanted:
        return [], key, {}
    rows = (await conn.execute(text("SELECT id, name, search_key, merged_into_id FROM persons"))).all()
    parent = {r.id: r.merged_into_id for r in rows if r.merged_into_id is not None}

    def root(i: int) -> int:
        for _ in range(50):
            if i not in parent:
                break
            i = parent[i]
        return i

    entries = []
    for r in rows:
        if any(w in r.search_key.translate(names.DROP_TABLE) for w in wanted):
            words = names.name_words(r.search_key)
            if wanted.intersection(words):
                entries.append(names.Entry(r.id, root(r.id), r.name, words))
    if not entries:
        return [], key, {}
    roots = sorted({e.root for e in entries})
    groups = await _people_groups(conn, roots)
    members = sorted({m for g in groups for m in g})
    with_faces = {
        r[0]
        for r in await conn.execute(
            text(
                "SELECT p FROM unnest(CAST(:ids AS bigint[])) AS p WHERE EXISTS"
                " (SELECT 1 FROM faces f WHERE f.person_id = p AND f.person_status = 'confirmed')"
                " OR EXISTS (SELECT 1 FROM video_people v WHERE v.person_id = p AND v.status <> 'removed')"
            ),
            {"ids": members},
        )
    }
    live = {rt for rt, g in zip(roots, groups, strict=True) if with_faces.intersection(g)}
    entries = [e for e in entries if e.root in live]
    found, used = names.recognise(tokens, entries)
    if not found:
        return [], key, {}
    return found, names.other_words(key, tokens, used), {r.id: r.name for r in rows}


def _search_people(found: list[names.Name], person_names: dict[int, str]) -> list[dict]:
    out = []
    for n in found:
        ordered = sorted(n.roots, key=lambda i: (not n.roots[i], person_names[i].casefold(), i))
        out.append({
            "text": n.text,
            "persons": [{"id": i, "name": person_names[i]} for i in ordered[:100]],
            "person_count": len(ordered),
        })
    return out


def _recent_key(score: float, i: int, taken: datetime | None) -> tuple:
    """Highest score first, then newest first (undated last), then the higher ID."""
    return (-score, taken is None, 0.0 if taken is None else -taken.timestamp(), -i)


async def _taken_at(conn: AsyncConnection, ids: list[int]) -> dict[int, datetime | None]:
    if not ids:
        return {}
    rows = await conn.execute(
        text("SELECT id, taken_at FROM assets WHERE id = ANY(CAST(:ids AS bigint[]))"), {"ids": ids}
    )
    return {r.id: r.taken_at for r in rows}


async def _people_ids(
    conn: AsyncConnection, where: list[str], p: dict, shown: str
) -> list[tuple[int, datetime | None]]:
    """The photos that show the people, at most `_EXACT_LIMIT + 1` of them (no order)."""
    rows = await conn.execute(
        text(
            f"SELECT a.id, a.taken_at FROM assets a {SUMMARY_JOIN}"
            f" WHERE {' AND '.join([*where, shown])} LIMIT {_EXACT_LIMIT + 1}"
        ),
        p,
    )
    return [(r.id, r.taken_at) for r in rows]


async def _people_photos(
    conn: AsyncConnection, where: list[str], p: dict, shown: str, limit: int
) -> list[tuple[int, datetime | None]]:
    """The newest `limit` photos that show the people."""
    rows = await conn.execute(
        text(
            f"SELECT a.id, a.taken_at FROM assets a {SUMMARY_JOIN}"
            f" WHERE {' AND '.join([*where, shown])}"
            f" ORDER BY a.taken_at DESC NULLS LAST, a.id DESC LIMIT {int(limit)}"
        ),
        p,
    )
    return [(r.id, r.taken_at) for r in rows]


async def _exact_similarity(
    conn: AsyncConnection, ids: list[int], model_id: int, key: str
) -> dict[int, float]:
    """Similarity of the given photos to the embedded text, by exact distance (no index)."""
    rows = await conn.execute(
        text(
            "SELECT e.asset_id AS id, 1 - (e.embedding::halfvec(768) <=> (SELECT embedding"
            " FROM query_embeddings WHERE model_id = :model AND query_key = :qkey)::halfvec(768)) AS sim"
            " FROM asset_embeddings e WHERE e.model_id = :model AND e.asset_id = ANY(CAST(:ids AS bigint[]))"
        ),
        {"ids": ids, "model": model_id, "qkey": key},
    )
    return {r.id: float(r.sim) for r in rows}


async def _index_complete(
    conn: AsyncConnection, found: list[tuple[int, float]], n: int, model_id: int, cut: float, scan: int
) -> bool:
    """True if nothing nearer than the cut-off can be missing from an index scan's answer.

    The scan went past the cut-off if it returned a photo below it. Fewer than `n` rows with none
    below means it ended: it saw everything only if the model has no more embeddings than it scans.
    """
    if any(sim < cut for _, sim in found):
        return True
    if len(found) >= n:
        return False
    count = (
        await conn.execute(
            text("SELECT count(*) FROM (SELECT 1 FROM asset_embeddings WHERE model_id = :m LIMIT :n) x"),
            {"m": model_id, "n": scan + 1},
        )
    ).scalar_one()
    return count <= scan


async def _by_date(
    conn: AsyncConnection, order: list[int], taken: dict[int, datetime | None], sort: str
) -> list[int]:
    """`order` sorted as `AssetSort` does: undated last, ties by ID."""
    if sort == "best":
        return order
    missing = [i for i in order if i not in taken]
    taken = {**taken, **await _taken_at(conn, missing)}
    if sort == "taken_asc":
        return sorted(order, key=lambda i: (taken[i] is None, taken[i].timestamp() if taken[i] else 0.0, i))
    return sorted(order, key=lambda i: (taken[i] is None, -taken[i].timestamp() if taken[i] else 0.0, -i))


def _result(
    body: SearchBody, items: list[dict], matched: dict[int, list[str]], order: list[int], *,
    status: str, total: int, minimum: bool, weak: int, people: list[dict], other: str,
) -> dict:
    items = [{"asset": items[i], "matched": matched[i]} for i in order if i in items]
    return {
        "items": items,
        "total": max(total, len(items)),
        "total_is_minimum": minimum,
        "weak_count": weak if status == "used" and not body.include_weak else 0,
        "semantic_status": status,
        "people": people,
        "other_words": other,
    }


async def _search_with_people(
    body: SearchBody, user, engine: AsyncEngine, key: str,
    found: list[names.Name], other: str, person_names: dict[int, str],
) -> dict:
    cut = _WEAK if body.include_weak else _STRONG
    async with engine.connect() as conn:
        by_name = [sorted(n.roots) for n in found]
        flat = sorted({i for ids in by_name for i in ids})
        groups = dict(zip(flat, await _people_groups(conn, flat), strict=True))
    if other:
        status, model_id = await _semantic_status(engine, user.id, other[:500])
    else:
        status, model_id = "not_needed", None

    async with engine.begin() as conn:
        where, p = await build_where(conn, body.filter, user)
        conds = []
        members = [sorted({m for i in ids for m in groups[i]}) for ids in by_name]
        with_videos = await people_with_videos(conn, members)
        for n, (group, videos) in enumerate(zip(members, with_videos, strict=True)):
            conds.append(person_condition(f":sp{n}", videos=videos))
            p[f"sp{n}"] = group
        shown = " AND ".join(conds)
        taken: dict[int, datetime | None] = {}
        kinds: dict[int, list[str]] = {}  # group 1
        minimum = False
        # The photos that show the people: up to _EXACT_LIMIT of them are listed here and used by ID
        # below; with more, the database collects them where it needs them.
        # (With names only nothing needs the list: the newest photos are asked for directly.)
        everyone = await _people_ids(conn, where, p, shown) if other else []
        small = bool(other) and len(everyone) <= _EXACT_LIMIT
        if small:
            taken.update(everyone)
            p["pids"] = [i for i, _ in everyone]
        # 1. photos of the people that match the other words by text; or all of them if none
        if other:
            words_ = _text_words(other)
            if not small:
                own = await _text_matches(conn, words_, [*where, shown], p)
            elif everyone:
                own = await _text_matches(conn, words_, ["a.id = ANY(CAST(:pids AS bigint[]))"], p)
            else:
                own = {}
            for i, (k, t) in own.items():
                kinds[i], taken[i] = ["person", *[x for x in k if x != "person"]], t
            capped = len(own) >= _TEXT_CANDIDATES
        else:
            newest = await _people_photos(conn, where, p, shown, _TEXT_CANDIDATES)
            for i, t in newest:
                kinds[i], taken[i] = ["person"], t
            capped = len(newest) >= _TEXT_CANDIDATES
        # 2. other photos that match the whole query by text; those that show the people move to 1.
        # Not done when group 1 is full, nor for a names-only search that asks for one photo (the app
        # reads the names that way): the counts are then a minimum.
        second: dict[int, list[str]] = {}
        if capped or (not other and body.limit == 1):
            minimum = True
        else:
            whole = await _text_matches(conn, _text_words(key), where, p)
            minimum = len(whole) >= _TEXT_CANDIDATES
            if small:
                pids = set(p["pids"])
                showing = {i for i in whole if i in pids}
            else:
                showing = {
                    r[0]
                    for r in await conn.execute(
                        text("SELECT a.id FROM assets a WHERE a.id = ANY(CAST(:ids AS bigint[]))"
                             f" AND {shown}"),
                        {"ids": list(whole), **{k: v for k, v in p.items() if k.startswith("sp")}},
                    )
                }
            for i, (k, t) in whole.items():
                if i in showing:
                    merged = kinds.setdefault(i, ["person"])
                    merged.extend(x for x in k if x not in merged)
                    taken[i] = t
                else:
                    second[i], taken[i] = k, t
        # similarity of the photos of the people to the other words
        sims: dict[int, float] = {}
        if other and model_id is not None and everyone:
            if small:  # exact distance: an index scan with a narrow filter would stop early and lose photos
                sims = await _exact_similarity(conn, p["pids"], model_id, other[:500])
                ranked = sorted(sims.values(), reverse=True)[:_MEANING_CANDIDATES]
                complete = len(sims) <= _MEANING_CANDIDATES or ranked[-1] < cut
            else:
                near = await _nearest(
                    conn, [*where, shown], p,
                    "SELECT embedding FROM query_embeddings WHERE model_id = :model AND query_key = :qkey",
                    model_id, _MEANING_CANDIDATES, {"qkey": other[:500]}, max_scan=_INDEX_SCAN_LIMIT,
                )
                sims = dict(near)
                complete = await _index_complete(
                    conn, near, _MEANING_CANDIDATES, model_id, cut, _INDEX_SCAN_LIMIT
                )
                if len(near) < _MEANING_CANDIDATES and not any(v < _WEAK for v in sims.values()):
                    # The scan ended before the cut-off (the person's photos lie far from the text, or
                    # in bursts): rank the newest photos of the people exactly, so the limit is filled.
                    newest = await _people_photos(conn, where, p, shown, _EXACT_LIMIT)
                    extra = await _exact_similarity(conn, [i for i, _ in newest], model_id, other[:500])
                    for i, v in extra.items():
                        sims.setdefault(i, v)
                    taken.update({i: t for i, t in newest if i not in taken})
                    complete = False
                taken.update({i: t for i, t in (await _taken_at(conn, list(sims))).items() if i not in taken})
            minimum = minimum or not complete
            for i in kinds:
                if sims.get(i, 0.0) >= cut:
                    kinds[i].insert(0, "meaning")

        def score(i: int, k: list[str]) -> float:
            return sum(_WEIGHTS[x] for x in k if x != "meaning") + sims.get(i, 0.0)

        nearest = sorted(sims, key=lambda i: -sims[i])[:_MEANING_CANDIDATES]
        meaning_only = [i for i in nearest if i not in kinds and i not in second]
        group3 = [i for i in meaning_only if sims[i] >= cut]
        weak = sum(1 for i in meaning_only if _WEAK <= sims[i] < _STRONG) if not body.include_weak else 0
        group1 = sorted(kinds, key=lambda i: _recent_key(score(i, kinds[i]), i, taken.get(i)))
        group2 = sorted(second, key=lambda i: _recent_key(score(i, second[i]), i, taken.get(i)))
        group3 = sorted(group3, key=lambda i: _recent_key(_WEIGHTS["person"] + sims[i], i, taken.get(i)))
        matched = {**kinds, **second, **{i: ["meaning", "person"] for i in group3}}
        total = len(kinds) + len(second) + len(group3)
        order = [*group1, *group2, *group3][: body.limit]
        order = await _by_date(conn, order, taken, body.sort)
        summaries = await _summaries(conn, order, user.id)
    return _result(body, summaries, matched, order, status=status, total=total, minimum=minimum,
                   weak=weak, people=_search_people(found, person_names), other=other)


@router.post("/search", operation_id="searchAssets", **role("member"))
async def search_assets(body: SearchBody, user: User, engine: Engine) -> dict:
    async with engine.connect() as conn:
        key = (
            await conn.execute(text("SELECT mm_search_key(CAST(:q AS text))"), {"q": body.query})
        ).scalar_one()
        key = key[:500]
        if not key:
            raise ApiError(422, "validation_failed", "the query has no words")
        found, other, person_names = await _recognise(conn, key)
    if found:
        return await _search_with_people(body, user, engine, key, found, other, person_names)
    cut = _WEAK if body.include_weak else _STRONG
    words = _text_words(key)
    status, model_id = await _semantic_status(engine, user.id, key)

    async with engine.begin() as conn:
        where, p = await build_where(conn, body.filter, user)
        matches = await _text_matches(conn, words, where, p)
        minimum = len(matches) >= _TEXT_CANDIDATES
        taken = {i: t for i, (_, t) in matches.items()}
        matched = {i: list(kinds) for i, (kinds, _) in matches.items()}
        sims: dict[int, float] = {}
        if model_id is not None:
            near = await _nearest(
                conn, where, p,
                "SELECT embedding FROM query_embeddings WHERE model_id = :model AND query_key = :qkey",
                model_id, _MEANING_CANDIDATES, {"qkey": key},
            )
            sims = dict(near)
            minimum = minimum or not await _index_complete(
                conn, near, _MEANING_CANDIDATES, model_id, cut, _DEFAULT_SCAN_LIMIT
            )
        scores = {i: sum(_WEIGHTS[n] for n in kinds) for i, (kinds, _) in matches.items()}
        weak = 0
        for i, sim in sims.items():
            if i in matches:
                scores[i] += sim
                if sim >= cut:
                    matched[i].insert(0, "meaning")
            elif sim >= cut:
                scores[i], matched[i] = sim, ["meaning"]
            elif sim >= _WEAK and not body.include_weak:
                weak += 1
        order = sorted(scores, key=lambda i: (-scores[i], -i))[: body.limit]
        order = await _by_date(conn, order, taken, body.sort)
        summaries = await _summaries(conn, order, user.id)
    return _result(body, summaries, matched, order, status=status, total=len(scores), minimum=minimum,
                   weak=weak, people=[], other=key)


@router.get("/assets/{id}/similar", operation_id="listSimilarAssets", **role("member"))
async def list_similar_assets(
    id: PathId, user: User, engine: Engine, limit: Annotated[int, Query(ge=1, le=500)] = 100
) -> dict:
    async with engine.begin() as conn:
        found = (
            await conn.execute(
                text(f"SELECT {hidden_asset('a')} AS hidden FROM assets a WHERE a.id = :id"), {"id": id}
            )
        ).first()
        if found is None or found.hidden:
            raise ApiError(404, "not_found", "no such photo")
        model_id = (await conn.execute(text(f"SELECT {_ACTIVE_EMBEDDING_MODEL}"))).scalar_one()
        own = (
            None
            if model_id is None
            else (
                await conn.execute(
                    text("SELECT 1 FROM asset_embeddings WHERE asset_id = :id AND model_id = :m"),
                    {"id": id, "m": model_id},
                )
            ).first()
        )
        if own is None:
            return {"items": [], "next_cursor": None, "prev_cursor": None}
        where, p = await build_where(conn, AssetFilter(), user)
        where.append("a.id <> :self")
        nearest = await _nearest(
            conn, where, p,
            "SELECT embedding FROM asset_embeddings WHERE asset_id = :self AND model_id = :model",
            model_id, limit, {"self": id},
        )
        summaries = await _summaries(conn, [i for i, _ in nearest], user.id)
    return {"items": [summaries[i] for i, _ in nearest if i in summaries],
            "next_cursor": None, "prev_cursor": None}
