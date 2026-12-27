"""Storing worker results (docs/architecture.md, "AI worker"). No model packages.

`backend/api` calls these inside the transaction of `finish_job`, after it has checked the lease and
that `result.model` is the active model of its kind (`model_id` here). Each function checks its
input again and raises `ResultInvalid` (the API answers 422); the transaction then rolls back, the
job is not finished and nothing is stored.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.ai.vectors import (
    ResultInvalid,
    check_box,
    check_embedding,
    check_score,
    iou,
    vector_literal,
)
from backend.core.events import publish, publish_asset_changes
from backend.core.jobs import enqueue

FACE_DIMS = 512
EMBEDDING_DIMS = 768
MATCH_IOU = 0.5  # "Faces again": 50% overlap or more
MAX_FACES = 300
MAX_GROUPS = 100_000
MAX_QUERY_KEY = 500
_CLUSTER_LOCK = "face_clusters"
_CHUNK = 20_000

# A file is visible when it is not an [Originals] copy and its source is in use (architecture.md,
# "Sources", Visibility). A photo is hidden when it has files and none of them is visible.
HIDDEN_SQL = (
    "(EXISTS (SELECT 1 FROM asset_files x WHERE x.asset_id = {a})"
    " AND NOT EXISTS (SELECT 1 FROM asset_files x WHERE x.asset_id = {a} AND NOT x.in_originals"
    " AND x.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)"
    " AND x.folder_id NOT IN (SELECT id FROM folders WHERE NOT in_scope)))"
)


def hidden_sql(asset_column: str) -> str:
    return HIDDEN_SQL.format(a=asset_column)


async def _require_image(conn: AsyncConnection, asset_id: int, what: str) -> None:
    """Videos get no AI (architecture.md, "Videos"): refuse before the database triggers have to."""
    kind = (
        await conn.execute(text("SELECT asset_type FROM assets WHERE id = :a"), {"a": asset_id})
    ).scalar_one_or_none()
    if kind == "video":
        raise ResultInvalid(f"{what} are not made for videos")


# ------------------------------------------------------------------ faces again


def match_faces(
    old: list[tuple[int, tuple[float, float, float, float]]],
    new: list[tuple[float, float, float, float]],
    min_iou: float = MATCH_IOU,
) -> dict[int, int]:
    """Pair new detections with existing faces, best overlap first. Returns {new index: old face id}."""
    pairs = []
    for i, box in enumerate(new):
        for face_id, old_box in old:
            overlap = iou(box, old_box)
            if overlap >= min_iou:
                pairs.append((-overlap, i, face_id))
    pairs.sort()
    taken_new: set[int] = set()
    taken_old: set[int] = set()
    matched: dict[int, int] = {}
    for _, i, face_id in pairs:
        if i in taken_new or face_id in taken_old:
            continue
        matched[i] = face_id
        taken_new.add(i)
        taken_old.add(face_id)
    return matched


@dataclass
class FacesStored:
    inserted: int = 0
    updated: int = 0
    deleted: int = 0
    suggest_queued: bool = False


async def store_detect_faces(
    conn: AsyncConnection, asset_id: int, model_id: int, faces: list[dict[str, Any]]
) -> FacesStored:
    """Apply a `detect_faces` result. Matched faces keep their names, suggestions and group."""
    if not isinstance(faces, list) or len(faces) > MAX_FACES:
        raise ResultInvalid(f"at most {MAX_FACES} faces")
    await _require_image(conn, asset_id, "faces")
    parsed = []
    for f in faces:
        try:
            parsed.append(
                (
                    check_box(f["box"]),
                    check_score(f["detection_score"]),
                    check_embedding(f["embedding"], FACE_DIMS),
                )
            )
        except (KeyError, TypeError) as exc:
            raise ResultInvalid("a face needs box, detection_score and embedding") from exc

    rows = (
        (
            await conn.execute(
                text(
                    "SELECT id, x, y, w, h, decided_by IS NOT NULL AS decided,"
                    " EXISTS (SELECT 1 FROM face_rejections r WHERE r.face_id = faces.id) AS rejected"
                    " FROM faces WHERE asset_id = :a ORDER BY id FOR UPDATE"
                ),
                {"a": asset_id},
            )
        )
        .mappings()
        .all()
    )
    old = [(r["id"], (r["x"], r["y"], r["w"], r["h"])) for r in rows]
    matched = match_faces(old, [p[0] for p in parsed])
    out = FacesStored()

    for i, (box, score, emb) in enumerate(parsed):
        params = {
            "x": box[0], "y": box[1], "w": box[2], "h": box[3],
            "s": score, "e": vector_literal(emb), "m": model_id,
        }  # fmt: skip
        if i in matched:
            await conn.execute(
                text(
                    "UPDATE faces SET x = :x, y = :y, w = :w, h = :h, detection_score = :s,"
                    " embedding = CAST(CAST(:e AS text) AS vector), model_id = :m WHERE id = :id"
                ),
                {**params, "id": matched[i]},
            )
            out.updated += 1
        else:
            await conn.execute(
                text(
                    "INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding)"
                    " VALUES (:a, :m, :x, :y, :w, :h, :s, CAST(CAST(:e AS text) AS vector))"
                ),
                {**params, "a": asset_id},
            )
            out.inserted += 1

    used = set(matched.values())
    for r in rows:
        if r["id"] not in used and not r["decided"] and not r["rejected"]:
            await conn.execute(text("DELETE FROM faces WHERE id = :id"), {"id": r["id"]})
            out.deleted += 1

    await publish_asset_changes(conn, [asset_id], ["faces"])
    out.suggest_queued = await _queue_suggestions(conn, asset_id, model_id)
    return out


async def _queue_suggestions(conn: AsyncConnection, asset_id: int, model_id: int) -> bool:
    """`suggest_people` for the photo if there is anything to suggest and somebody to suggest."""
    useful = (
        await conn.execute(
            text(
                "SELECT NOT " + hidden_sql(":a")  # noqa: S608 - constants only
                + " AND EXISTS (SELECT 1 FROM faces WHERE asset_id = :a AND decided_by IS NULL"
                " AND model_id = :m)"
                " AND EXISTS (SELECT 1 FROM faces WHERE person_status = 'confirmed' AND model_id = :m)"
            ),
            {"a": asset_id, "m": model_id},
        )
    ).scalar_one()
    if useful:
        await enqueue(conn, "suggest_people", f"asset:{asset_id}", asset_id)
    return bool(useful)


# ------------------------------------------------------------------ embeddings


async def store_embed_image(
    conn: AsyncConnection, asset_id: int, model_id: int, embedding: list[float]
) -> None:
    emb = check_embedding(embedding, EMBEDDING_DIMS)
    await _require_image(conn, asset_id, "search embeddings")
    await conn.execute(
        text(
            "INSERT INTO asset_embeddings (asset_id, model_id, embedding)"
            " VALUES (:a, :m, CAST(CAST(:e AS text) AS vector))"
            " ON CONFLICT (asset_id, model_id) DO UPDATE"
            " SET embedding = EXCLUDED.embedding, created_at = now()"
        ),
        {"a": asset_id, "m": model_id, "e": vector_literal(emb)},
    )


async def store_embed_text(
    conn: AsyncConnection, model_id: int, query_key: str, embedding: list[float]
) -> None:
    """`query_key` is the job's `payload.text`, the search key the waiting search reads."""
    if not query_key or len(query_key) > MAX_QUERY_KEY:
        raise ResultInvalid("query key is empty or too long")
    emb = check_embedding(embedding, EMBEDDING_DIMS)
    await conn.execute(
        text(
            "INSERT INTO query_embeddings (model_id, query_key, embedding)"
            " VALUES (:m, :k, CAST(CAST(:e AS text) AS vector))"
            " ON CONFLICT (model_id, query_key) DO UPDATE"
            " SET embedding = EXCLUDED.embedding, last_used_at = now()"
        ),
        {"m": model_id, "k": query_key, "e": vector_literal(emb)},
    )


# ------------------------------------------------------------------ grouping


def check_clusters(clusters: object) -> list[list[int]]:
    if not isinstance(clusters, list) or len(clusters) > MAX_GROUPS:
        raise ResultInvalid("clusters must be a list of at most 100000 groups")
    seen: set[int] = set()
    out: list[list[int]] = []
    for group in clusters:
        if not isinstance(group, list) or len(group) < 2 or len(group) > MAX_GROUPS:
            raise ResultInvalid("a group needs two or more faces")
        for face_id in group:
            if isinstance(face_id, bool) or not isinstance(face_id, int) or face_id < 1:
                raise ResultInvalid("face IDs must be positive integers")
            if face_id in seen:
                raise ResultInvalid("a face is in two groups")
            seen.add(face_id)
        out.append(list(group))
    return out


async def store_clusters(conn: AsyncConnection, model_id: int, clusters: list[list[int]]) -> int:
    """Replace every group of unnamed faces. Returns the number of groups kept."""
    groups = check_clusters(clusters)
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": _CLUSTER_LOCK}
    )
    # Faces keep their revision: cluster_id is not a column the revision trigger watches (0013).
    await conn.execute(text("DELETE FROM face_clusters"))

    all_ids = [f for g in groups for f in g]
    eligible: set[int] = set()
    for start in range(0, len(all_ids), _CHUNK):
        rows = await conn.execute(
            text(
                "SELECT f.id FROM faces f WHERE f.id = ANY(:ids) AND f.decided_by IS NULL"  # noqa: S608
                " AND f.model_id = :m AND NOT " + hidden_sql("f.asset_id")
            ),
            {"ids": all_ids[start : start + _CHUNK], "m": model_id},
        )
        eligible.update(rows.scalars())
    kept = [g for g in ([f for f in grp if f in eligible] for grp in groups) if len(g) >= 2]

    if kept:
        cluster_ids = (
            await conn.execute(
                text(
                    "INSERT INTO face_clusters (model_id) SELECT :m FROM generate_series(1, :n)"
                    " RETURNING id"
                ),
                {"m": model_id, "n": len(kept)},
            )
        ).scalars().all()
        pairs = [(f, cid) for cid, grp in zip(cluster_ids, kept, strict=True) for f in grp]
        for start in range(0, len(pairs), _CHUNK):
            chunk = pairs[start : start + _CHUNK]
            await conn.execute(
                text(
                    "UPDATE faces f SET cluster_id = v.cid FROM"
                    " unnest(CAST(:fids AS bigint[]), CAST(:cids AS bigint[])) AS v(fid, cid)"
                    " WHERE f.id = v.fid"
                ),
                {"fids": [p[0] for p in chunk], "cids": [p[1] for p in chunk]},
            )
    await publish(conn, "face_clusters.changed", {"cluster_count": len(kept)})
    if kept:  # new groups have no suggested name until suggest_groups ran
        await conn.execute(text("SELECT queue_group_suggestions()"))
    return len(kept)
