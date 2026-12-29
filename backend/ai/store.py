"""Storing worker results (docs/architecture.md, "AI worker"). No model packages.

`backend/api` calls these inside the transaction of `finish_job`, after it has checked the lease and
that `result.model` is the active model of its kind (`model_id` here). Each function checks its
input again and raises `ResultInvalid` (the API answers 422); the transaction then rolls back, the
job is not finished and nothing is stored.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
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
MATCH_MS = 1000  # "Faces again" on a video: the new face is within 1 s of the old one
MAX_TRACK = 32767
KEEP_PER_TRACK = 3
MIN_TRACK_GAP_MS = 1000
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


# ------------------------------------------------------------------ faces in videos

# Writes the crop of a stored face from its frame: (face id, frame index, box (x, y, w, h) as fractions).
# Called before the commit (temporary name, then rename); backend/core provides it (architecture.md,
# "Faces in videos", Crops). A failure aborts the transaction.
CropWriter = Callable[[int, int, tuple[float, float, float, float]], Awaitable[None] | None]


def match_video_faces(
    old: list[tuple[int, int, tuple[float, float, float, float]]],
    new: list[tuple[int, tuple[float, float, float, float]]],
    min_iou: float = MATCH_IOU,
    max_ms: int = MATCH_MS,
) -> dict[int, int]:
    """Pair new faces `(video_ms, box)` with old faces `(id, video_ms, box)`: within `max_ms` of each
    other and `min_iou` overlap, best overlap first. Returns {new index: old face id}."""
    pairs = []
    for i, (ms, box) in enumerate(new):
        for face_id, old_ms, old_box in old:
            if abs(ms - old_ms) > max_ms:
                continue
            overlap = iou(box, old_box)
            if overlap >= min_iou:
                pairs.append((-overlap, abs(ms - old_ms), i, face_id))
    pairs.sort()
    taken_new: set[int] = set()
    taken_old: set[int] = set()
    matched: dict[int, int] = {}
    for _, _, i, face_id in pairs:
        if i in taken_new or face_id in taken_old:
            continue
        matched[i] = face_id
        taken_new.add(i)
        taken_old.add(face_id)
    return matched


@dataclass
class VideoFacesStored:
    inserted: int = 0
    updated: int = 0
    deleted: int = 0
    deleted_face_ids: list[int] = field(default_factory=list)  # delete their crops after the commit
    face_ids: list[int] = field(default_factory=list)  # every face of this result (crops written)
    suggest_queued: bool = False


def check_video_faces(result: dict[str, Any], frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate the `faces` of a `detect_video_faces` result against the job's frames.

    Returns dicts with `frame`, `ms`, `track`, `box`, `score`, `embedding`. The rules of the contract:
    at most 300 faces; at most 3 per track, at least 1 s apart in a track, two faces of one frame
    never in one track."""
    faces = result.get("faces")
    if not isinstance(faces, list) or len(faces) > MAX_FACES:
        raise ResultInvalid(f"at most {MAX_FACES} faces")
    out: list[dict[str, Any]] = []
    for f in faces:
        try:
            frame, track = f["frame"], f["track"]
            if isinstance(frame, bool) or not isinstance(frame, int) or not 0 <= frame < len(frames):
                raise ResultInvalid("frame is not in the job's list")
            if isinstance(track, bool) or not isinstance(track, int) or not 0 <= track <= MAX_TRACK:
                raise ResultInvalid("track must be between 0 and 32767")
            out.append(
                {
                    "frame": frame,
                    "ms": int(frames[frame]["ms"]),
                    "track": track,
                    "box": check_box(f["box"]),
                    "score": check_score(f["detection_score"]),
                    "embedding": check_embedding(f["embedding"], FACE_DIMS),
                }
            )
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ResultInvalid):
                raise
            raise ResultInvalid("a face needs frame, track, box, detection_score and embedding") from exc
    by_track: dict[int, list[dict[str, Any]]] = {}
    for f in out:
        by_track.setdefault(f["track"], []).append(f)
    for members in by_track.values():
        if len(members) > KEEP_PER_TRACK:
            raise ResultInvalid("at most 3 faces per track")
        if len({m["frame"] for m in members}) != len(members):
            raise ResultInvalid("two faces of one frame in one track")
        times = sorted(m["ms"] for m in members)
        if any(b - a < MIN_TRACK_GAP_MS for a, b in zip(times, times[1:], strict=False)):
            raise ResultInvalid("faces of one track must be 1 second apart")
    return out


async def store_detect_video_faces(
    conn: AsyncConnection,
    asset_id: int,
    model_id: int,
    result: dict[str, Any],
    frames: list[dict[str, Any]],
    crop: CropWriter | None = None,
) -> VideoFacesStored:
    """Apply a `detect_video_faces` result ("Faces again" with time; docs: "Faces in videos", Storing).

    `frames` is the job's `payload.frames` (each with `ms`); `crop` writes the crop of every face stored
    (before the commit; the caller deletes the crops of `deleted_face_ids` after it). Matched faces
    keep their names, suggestions and refusals; the unmatched old faces without a decision or a
    refusal go; new track numbers start past the tracks of old faces that stay."""
    kind = (
        await conn.execute(text("SELECT asset_type FROM assets WHERE id = :a"), {"a": asset_id})
    ).scalar_one_or_none()
    if kind != "video":
        raise ResultInvalid("video faces are only for videos")
    method = result.get("method")
    read = result.get("frames_read")
    if not isinstance(method, str) or not 1 <= len(method) <= 100:
        raise ResultInvalid("method must be a short text")
    if isinstance(read, bool) or not isinstance(read, int) or read < 0:
        raise ResultInvalid("frames_read must be a number")
    parsed = check_video_faces(result, frames)

    rows = (
        (
            await conn.execute(
                text(
                    "SELECT id, video_ms, video_track, x, y, w, h, decided_by IS NOT NULL AS decided,"
                    " EXISTS (SELECT 1 FROM face_rejections r WHERE r.face_id = faces.id) AS rejected"
                    " FROM faces WHERE asset_id = :a ORDER BY id FOR UPDATE"
                ),
                {"a": asset_id},
            )
        )
        .mappings()
        .all()
    )
    matched = match_video_faces(
        [(r["id"], r["video_ms"], (r["x"], r["y"], r["w"], r["h"])) for r in rows],
        [(p["ms"], p["box"]) for p in parsed],
    )
    used = set(matched.values())
    stays = [r for r in rows if r["id"] in used or r["decided"] or r["rejected"]]
    unmatched_kept = [r["video_track"] for r in stays if r["id"] not in used]
    offset = max(unmatched_kept) + 1 if unmatched_kept else 0
    if offset + max((p["track"] for p in parsed), default=-1) > MAX_TRACK:
        raise ResultInvalid("too many tracks")

    out = VideoFacesStored()
    for i, p in enumerate(parsed):
        box = p["box"]
        params = {
            "x": box[0], "y": box[1], "w": box[2], "h": box[3], "s": p["score"],
            "e": vector_literal(p["embedding"]), "m": model_id, "ms": p["ms"], "t": p["track"] + offset,
        }  # fmt: skip
        if i in matched:
            face_id = matched[i]
            await conn.execute(
                text(
                    "UPDATE faces SET x = :x, y = :y, w = :w, h = :h, detection_score = :s,"
                    " embedding = CAST(CAST(:e AS text) AS vector), model_id = :m,"
                    " video_ms = :ms, video_track = :t WHERE id = :id"
                ),
                {**params, "id": face_id},
            )
            out.updated += 1
        else:
            face_id = (
                await conn.execute(
                    text(
                        "INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding,"
                        " video_ms, video_track) VALUES (:a, :m, :x, :y, :w, :h, :s,"
                        " CAST(CAST(:e AS text) AS vector), :ms, :t) RETURNING id"
                    ),
                    {**params, "a": asset_id},
                )
            ).scalar_one()
            out.inserted += 1
        out.face_ids.append(face_id)
        if crop is not None:
            done = crop(face_id, p["frame"], box)
            if inspect.isawaitable(done):
                await done

    for r in rows:
        if r["id"] not in used and not r["decided"] and not r["rejected"]:
            await conn.execute(text("DELETE FROM faces WHERE id = :id"), {"id": r["id"]})
            out.deleted += 1
            out.deleted_face_ids.append(r["id"])

    await conn.execute(text("UPDATE assets SET video_faces_at = now() WHERE id = :a"), {"a": asset_id})
    await publish_asset_changes(conn, [asset_id], ["faces"])
    out.suggest_queued = await _queue_suggestions(conn, asset_id, model_id)
    return out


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
                " AND f.video_ms IS NULL AND f.model_id = :m AND NOT " + hidden_sql("f.asset_id")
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
