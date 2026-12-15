"""Search by free text (words and meaning) and photos that look alike.

Text matching always runs. Meaning (SigLIP 2) is added when the query has an embedding, made by the
AI worker on the PC and kept in `query_embeddings`; `semantic_status` tells the client what
happened. The search never waits longer than 3 seconds for the worker and never fails because of it
(docs/architecture.md, "AI worker", "Search").
"""

from __future__ import annotations

import asyncio
import time
from typing import Annotated

from fastapi import Query
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from backend.api.common import Body, PathId, hidden_asset
from backend.api.errors import ApiError
from backend.api.filters import SUMMARY_COLUMNS, SUMMARY_JOIN, AssetFilter, build_where, summary_dict
from backend.api.guard import Engine, User, new_router, role
from backend.core.jobs import enqueue

router = new_router()

_WAIT_SECONDS = 3.0
_POLL_SECONDS = 0.1
_MAX_WORDS = 8
_TEXT_CANDIDATES = 1000
_WEIGHTS = {"person": 2.0, "tag": 1.5, "place": 1.0, "description": 1.0, "file_name": 0.5}
_ACTIVE_EMBEDDING_MODEL = "(SELECT id FROM ai_models WHERE kind = 'embedding' AND is_active)"


class SearchBody(Body):
    query: Annotated[str, Field(min_length=1, max_length=300)]
    filter: AssetFilter = Field(default_factory=AssetFilter)
    limit: Annotated[int, Field(ge=1, le=500)] = 200


def _like_words(words: list[str], expr: str, params: dict) -> str:
    """`expr` contains every word; the words are bind parameters with LIKE characters escaped."""
    parts = []
    for i, word in enumerate(words):
        params[f"w{i}"] = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        parts.append(f"{expr} LIKE '%' || :w{i} || '%'")
    return "(" + " AND ".join(parts) + ")"


def _text_flags(words: list[str], params: dict) -> dict[str, str]:
    flags = {
        "person": "EXISTS (SELECT 1 FROM faces fc JOIN persons pe ON pe.id = fc.person_id"
        " WHERE fc.asset_id = a.id AND fc.person_status = 'confirmed' AND "
        + _like_words(words, "pe.search_key", params) + ")",
        "tag": "EXISTS (SELECT 1 FROM asset_tags xt JOIN tags t ON t.id = xt.tag_id"
        " WHERE xt.asset_id = a.id AND xt.status <> 'rejected' AND "
        + _like_words(words, "t.search_key", params) + ")",
        "description": "EXISTS (SELECT 1 FROM asset_descriptions d WHERE d.asset_id = a.id"
        " AND d.status <> 'rejected' AND " + _like_words(words, "mm_search_key(d.body)", params) + ")",
        "file_name": "EXISTS (SELECT 1 FROM asset_files sf WHERE sf.asset_id = a.id AND NOT sf.in_originals"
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
) -> dict[int, list[str]]:
    params = dict(p)
    flags = _text_flags(words, params)
    selected = ", ".join(f"({sql}) AS m_{name}" for name, sql in flags.items())
    anything = " OR ".join(f"({sql})" for sql in flags.values())
    rows = (
        await conn.execute(
            text(
                f"SELECT a.id, {selected} FROM assets a {SUMMARY_JOIN}"
                f" WHERE {' AND '.join(where) or 'true'} AND ({anything})"
                f" ORDER BY a.taken_at DESC NULLS LAST, a.id DESC LIMIT {_TEXT_CANDIDATES}"
            ),
            params,
        )
    ).mappings().all()
    return {r["id"]: [n for n in flags if r[f"m_{n}"]] for r in rows}


async def _set_vector_search(conn: AsyncConnection) -> None:
    await conn.execute(text("SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true)"))
    await conn.execute(text("SELECT set_config('hnsw.ef_search', '100', true)"))


async def _nearest(
    conn: AsyncConnection, where: list[str], p: dict, vector_sql: str, model_id: int, n: int, extra: dict
) -> list[tuple[int, float]]:
    """The `n` photos nearest to the vector `vector_sql` (a scalar sub-query), as (id, similarity)."""
    await _set_vector_search(conn)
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


@router.post("/search", operation_id="searchAssets", **role("member"))
async def search_assets(body: SearchBody, user: User, engine: Engine) -> dict:
    async with engine.connect() as conn:
        key = (
            await conn.execute(text("SELECT mm_search_key(CAST(:q AS text))"), {"q": body.query})
        ).scalar_one()
    key = key[:500]
    if not key:
        raise ApiError(422, "validation_failed", "the query has no words")
    words = key.split()[:_MAX_WORDS]
    status, model_id = await _semantic_status(engine, user.id, key)

    async with engine.begin() as conn:
        where, p = await build_where(conn, body.filter, user)
        matches = await _text_matches(conn, words, where, p)
        scores = {i: sum(_WEIGHTS[n] for n in names) for i, names in matches.items()}
        matched = {i: list(names) for i, names in matches.items()}
        if model_id is not None:
            found = await _nearest(
                conn, where, p,
                "SELECT embedding FROM query_embeddings WHERE model_id = :model AND query_key = :qkey",
                model_id, body.limit, {"qkey": key},
            )
            for asset_id, sim in found:
                scores[asset_id] = scores.get(asset_id, 0.0) + sim
                matched.setdefault(asset_id, []).insert(0, "meaning")
        order = sorted(scores, key=lambda i: (-scores[i], -i))[: body.limit]
        summaries = await _summaries(conn, order, user.id)
    return {
        "items": [{"asset": summaries[i], "matched": matched[i]} for i in order if i in summaries],
        "semantic_status": status,
    }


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
