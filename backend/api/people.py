"""People, faces and groups of faces.

Members name faces and people; only the admin merges people (a merge cannot be undone). Faces come
from the AI worker and are read only for the active face model, on photos that are not hidden.
New suggestions are queued (`suggest_people`) in the transaction of the decision that causes them
(docs/architecture.md, "AI worker").
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
from typing import Annotated, Literal

from fastapi import Query, Request, Response
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.api.assets import _etag, _not_modified
from backend.api.common import (
    Body,
    Id,
    PageCursor,
    PageLimit,
    PathId,
    Revision,
    abandon_change,
    audit,
    begin_change,
    decode_cursor,
    encode_cursor,
    end_change,
    fingerprint,
    hidden_asset,
    visible_asset,
)
from backend.api.errors import ApiError
from backend.api.guard import Config, Engine, User, new_router, role
from backend.core.db import is_retryable, run_transaction
from backend.core.events import publish, publish_asset_changes
from backend.core.facecrop import crop_webp
from backend.core import videofaces
from backend.core.jobs import enqueue, queue_group_suggestions
from backend.core.playback import playback_path
from backend.core.video import VideoTimeout, VideoToolMissing
from backend.core.visibility import visible_file

router = new_router()

PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
RevisionParam = Annotated[int, Query(ge=1, le=2_147_483_647)]
PersonStatus = Literal["none", "suggested", "confirmed", "ignored", "not_a_face"]

_ACTIVE_FACE_MODEL = "(SELECT id FROM ai_models WHERE kind = 'face' AND is_active)"

# ---------------------------------------------------------------- People

def _listed(a: str) -> str:
    """The photo list's rule: a present file outside [Originals]. Lists and counts use it."""
    return (
        f"EXISTS (SELECT 1 FROM asset_files lf WHERE lf.asset_id = {a}.id"
        f" AND lf.status = 'present' AND {visible_file('lf')})"
    )


# Photos `queryAssets` lists for person_ids = [p]: confirmed faces of p and of everybody merged into
# p (the filter's rule), each photo once, with a present copy outside [Originals]. One grouped
# query for all people; `:pid` limits it to one person.
_PERSON_SQL = f"""
WITH RECURSIVE grp(root, id) AS (
  SELECT p.id, p.id FROM persons p
  WHERE (CAST(:pid AS bigint) IS NULL AND p.merged_into_id IS NULL) OR p.id = CAST(:pid AS bigint)
  UNION ALL
  SELECT g.root, c.id FROM grp g JOIN persons c ON c.merged_into_id = g.id),
-- The faces of the people involved, read once (45,000 rows for 28 people). The first step reads them
-- from the person index; only then is each one checked against its photo's files, so the plan
-- does not depend on table statistics. The visible-file rule is the one of `_listed` and of the
-- photo count (a present file outside [Originals], in a source in use).
fr0 AS MATERIALIZED (
  SELECT f.id, f.person_id, f.person_status, f.asset_id, f.detection_score, f.video_ms,
         (f.model_id = {_ACTIVE_FACE_MODEL}) AS active
  FROM faces f
  WHERE f.person_id IN (SELECT id FROM grp) AND f.person_status IN ('confirmed', 'suggested')),
fr AS MATERIALIZED (
  SELECT * FROM fr0 f
  WHERE EXISTS (SELECT 1 FROM asset_files lf WHERE lf.asset_id = f.asset_id
                AND lf.status = 'present' AND {visible_file('lf')})),
-- The videos the people are confirmed or probable in (rows of video_people that are not removed), with
-- the same visible-file rule. A few hundred rows: at most one per video and person.
vr AS MATERIALIZED (
  SELECT v.person_id, v.asset_id, v.status FROM video_people v
  WHERE v.person_id IN (SELECT id FROM grp) AND v.status <> 'removed'
    AND EXISTS (SELECT 1 FROM asset_files lf WHERE lf.asset_id = v.asset_id
                AND lf.status = 'present' AND {visible_file('lf')})),
counts AS (
  SELECT person_id,
    count(*) FILTER (WHERE person_status = 'confirmed' AND active) AS confirmed_count,
    count(*) FILTER (WHERE person_status = 'suggested' AND active) AS suggested_count,
    max(detection_score) FILTER (WHERE person_status = 'confirmed' AND active AND video_ms IS NULL) AS top_photo,
    max(detection_score) FILTER (WHERE person_status = 'confirmed' AND active) AS top_any
  FROM fr GROUP BY person_id),
-- The cover: the best confirmed face on a photo, then the lowest id (aggregates, no sorting of 45,000
-- rows); a face on a video only for a person with no confirmed face on a photo.
covers AS (
  SELECT c.person_id, min(c.id) AS id
  FROM fr c JOIN counts t ON t.person_id = c.person_id
    AND c.detection_score = coalesce(t.top_photo, t.top_any)
    AND (t.top_photo IS NULL OR c.video_ms IS NULL)
  WHERE c.person_status = 'confirmed' AND c.active
  GROUP BY c.person_id),
-- Photos only: a confirmed face on a video counts for the video (video_counts), never as a photo.
-- Counting by grouping (hash), not by count(DISTINCT), which sorts.
photo_counts AS (
  SELECT root, count(*) AS n FROM (
    SELECT g.root, fr.asset_id
    FROM grp g JOIN fr ON fr.person_id = g.id AND fr.person_status = 'confirmed' AND fr.video_ms IS NULL
    GROUP BY g.root, fr.asset_id) d
  GROUP BY root),
-- Videos once per surviving person; only probable when no merged person is confirmed in it.
video_counts AS (
  SELECT root, count(*) FILTER (WHERE confirmed) AS n, count(*) FILTER (WHERE NOT confirmed) AS probable FROM (
    SELECT g.root, vr.asset_id, bool_or(vr.status = 'confirmed') AS confirmed
    FROM grp g JOIN vr ON vr.person_id = g.id
    GROUP BY g.root, vr.asset_id) d
  GROUP BY root)
SELECT p.id, p.name, p.revision, p.merged_into_id,
  coalesce(p.cover_face_id, cv.id) AS cover_face_id,
  coalesce(c.confirmed_count, 0) AS confirmed_count,
  coalesce(c.suggested_count, 0) AS suggested_count,
  coalesce(pc.n, 0) AS photo_count,
  coalesce(vc.n, 0) AS video_count,
  coalesce(vc.probable, 0) AS probable_video_count
FROM persons p
LEFT JOIN counts c ON c.person_id = p.id
LEFT JOIN covers cv ON cv.person_id = p.id
LEFT JOIN photo_counts pc ON pc.root = p.id
LEFT JOIN video_counts vc ON vc.root = p.id
"""


def person_dict(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "cover_face_id": row["cover_face_id"],
        "confirmed_count": row["confirmed_count"],
        "suggested_count": row["suggested_count"],
        "photo_count": row["photo_count"],
        "video_count": row["video_count"],
        "probable_video_count": row["probable_video_count"],
        "revision": row["revision"],
    }


async def _load_person(conn: AsyncConnection, person_id: int) -> dict:
    row = (
        await conn.execute(text(_PERSON_SQL + " WHERE p.id = :id"), {"id": person_id, "pid": person_id})
    ).mappings().first()
    if row is None:
        raise ApiError(404, "not_found", "no such person")
    return person_dict(row)


async def _announce_person(conn: AsyncConnection, person_id: int, merged_into: int | None = None) -> None:
    await publish(conn, "person.changed", {"person_id": person_id, "merged_into_id": merged_into})


@router.get("/people", operation_id="listPeople", **role("member"))
async def list_people(user: User, engine: Engine) -> dict:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(_PERSON_SQL + " WHERE p.merged_into_id IS NULL ORDER BY p.search_key, p.id"),
                {"pid": None},
            )
        ).mappings().all()
    return {"items": [person_dict(r) for r in rows]}


class CreatePersonBody(Body):
    name: PersonName


@router.post("/people", operation_id="createPerson", status_code=201, **role("member"))
async def create_person(body: CreatePersonBody, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        person_id = (
            await conn.execute(
                text("INSERT INTO persons (name, created_by) VALUES (:n, :u) RETURNING id"),
                {"n": body.name, "u": user.id},
            )
        ).scalar_one()
        await audit(conn, user.id, "person.create", "person", person_id)
        await _announce_person(conn, person_id)
        return await _load_person(conn, person_id)


@router.get("/people/{id}", operation_id="getPerson", **role("member"))
async def get_person(id: PathId, user: User, engine: Engine) -> dict:
    async with engine.connect() as conn:
        root = (
            await conn.execute(
                text(
                    "WITH RECURSIVE up(id, next, depth) AS ("
                    " SELECT id, merged_into_id, 0 FROM persons WHERE id = :id"
                    " UNION ALL SELECT p.id, p.merged_into_id, up.depth + 1"
                    " FROM up JOIN persons p ON p.id = up.next WHERE up.depth < 50)"
                    " SELECT id FROM up WHERE next IS NULL"
                ),
                {"id": id},
            )
        ).scalar_one_or_none()
        if root is None:
            raise ApiError(404, "not_found", "no such person")
        return await _load_person(conn, root)


async def _locked_person(conn: AsyncConnection, person_id: int):
    row = (
        await conn.execute(
            text("SELECT id, revision, merged_into_id FROM persons WHERE id = :id FOR UPDATE"),
            {"id": person_id},
        )
    ).mappings().first()
    if row is None:
        raise ApiError(404, "not_found", "no such person")
    return row


def _check_person_revision(row, revision: int) -> None:
    if row["revision"] != revision:
        raise ApiError(
            409, "revision_conflict", "it was changed by somebody else",
            {"current_revision": row["revision"]},
        )


class UpdatePersonBody(Body):
    revision: Revision
    name: PersonName | None = None
    cover_face_id: Id | None = None

    @model_validator(mode="after")
    def _name_not_null(self):
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        return self


@router.patch("/people/{id}", operation_id="updatePerson", **role("member"))
async def update_person(id: PathId, body: UpdatePersonBody, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        row = await _locked_person(conn, id)
        if row["merged_into_id"] is not None:
            raise ApiError(409, "person_merged", "this person was merged into another")
        _check_person_revision(row, body.revision)
        changes: dict = {}
        if "name" in body.model_fields_set:
            changes["name"] = body.name
        if "cover_face_id" in body.model_fields_set:
            if body.cover_face_id is not None:
                ok = (
                    await conn.execute(
                        text(
                            "SELECT 1 FROM faces WHERE id = :f AND person_id = :p"
                            " AND person_status = 'confirmed'"
                        ),
                        {"f": body.cover_face_id, "p": id},
                    )
                ).first()
                if ok is None:
                    raise ApiError(
                        422, "validation_failed", "the cover must be a face confirmed as this person"
                    )
            changes["cover_face_id"] = body.cover_face_id
        if changes:
            sets = ", ".join(f"{k} = :{k}" for k in changes)  # keys are constants
            await conn.execute(
                text(f"UPDATE persons SET {sets}, updated_at = now() WHERE id = :id"), {**changes, "id": id}
            )
            await audit(conn, user.id, "person.update", "person", id)
            await _announce_person(conn, id)
        return await _load_person(conn, id)


@router.delete("/people/{id}", operation_id="deletePerson", status_code=204, **role("member"))
async def delete_person(id: PathId, revision: RevisionParam, user: User, engine: Engine) -> Response:
    async def work(conn: AsyncConnection) -> None:
        row = await _locked_person(conn, id)
        if row["merged_into_id"] is not None:
            raise ApiError(409, "person_merged", "this person was merged into another")
        _check_person_revision(row, revision)
        in_use = (
            await conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM faces WHERE person_id = :id"
                    " AND person_status = 'confirmed')"
                    " OR EXISTS (SELECT 1 FROM video_people WHERE person_id = :id AND status = 'confirmed')"
                    " OR EXISTS (SELECT 1 FROM ai_facts WHERE person_id = :id)"
                    " OR EXISTS (SELECT 1 FROM persons WHERE merged_into_id = :id)"
                ),
                {"id": id},
            )
        ).scalar_one()
        if in_use:
            raise ApiError(409, "person_in_use", "faces, videos, facts or merged people refer to this person")
        # Only suggestions are left. They go, and so do the answers "not this person". So do the
        # guesses and removals in videos (the foreign key cascades); the videos are told.
        videos = list(
            (
                await conn.execute(
                    text("SELECT asset_id FROM video_people WHERE person_id = :id ORDER BY asset_id"),
                    {"id": id},
                )
            ).scalars()
        )
        await conn.execute(
            text(
                "UPDATE faces SET person_id = NULL, person_status = 'none', match_score = NULL"
                " WHERE person_id = :id"
            ),
            {"id": id},
        )
        await conn.execute(text("DELETE FROM face_rejections WHERE person_id = :id"), {"id": id})
        await conn.execute(text("UPDATE persons SET cover_face_id = NULL WHERE id = :id"), {"id": id})
        await conn.execute(text("DELETE FROM persons WHERE id = :id"), {"id": id})
        await audit(conn, user.id, "person.delete", "person", id)
        await publish(conn, "person.changed", {"person_id": id, "merged_into_id": None, "deleted": True})
        await publish_asset_changes(conn, videos, ["people"])

    await run_transaction(engine, work)
    return Response(status_code=204)


class MergeBody(Body):
    revision: Revision
    into_person_id: Id
    into_revision: Revision


@router.post("/people/{id}/merge", operation_id="mergePerson", **role("admin"))
async def merge_person(id: PathId, body: MergeBody, user: User, engine: Engine) -> dict:
    if body.into_person_id == id:
        raise ApiError(422, "validation_failed", "a person cannot be merged into themselves")

    async def work(conn: AsyncConnection) -> dict:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, revision, merged_into_id FROM persons WHERE id = ANY(CAST(:ids AS bigint[]))"
                    " ORDER BY id FOR UPDATE"
                ),
                {"ids": [id, body.into_person_id]},
            )
        ).mappings().all()
        by_id = {r["id"]: r for r in rows}
        if id not in by_id or body.into_person_id not in by_id:
            raise ApiError(404, "not_found", "no such person")
        if any(r["merged_into_id"] is not None for r in rows):
            raise ApiError(409, "person_merged", "a merged person cannot take part in a merge")
        _check_person_revision(by_id[id], body.revision)
        _check_person_revision(by_id[body.into_person_id], body.into_revision)
        try:
            async with conn.begin_nested():
                await conn.execute(
                    text("SELECT merge_persons(:s, :t)"), {"s": id, "t": body.into_person_id}
                )
        except DBAPIError as exc:
            if is_retryable(exc):  # cancelled by the database: run the whole transaction again
                raise
            raise ApiError(409, "person_merged", "these people cannot be merged") from exc
        await enqueue(
            conn, "suggest_people", f"person:{body.into_person_id}",
            payload={"person_id": body.into_person_id}, created_by=user.id,
        )
        await queue_group_suggestions(conn, user.id)
        await audit(conn, user.id, "person.merge", "person", id, {"into": body.into_person_id})
        await _announce_person(conn, id, body.into_person_id)
        await _announce_person(conn, body.into_person_id)
        await publish(conn, "resync", {"reason": "merge"})
        return await _load_person(conn, body.into_person_id)

    return await run_transaction(engine, work)


# ---------------------------------------------------------------- People in videos


class BulkVideoPeopleBody(Body):
    asset_ids: Annotated[list[Id], Field(min_length=1, max_length=1000)]
    person_ids: Annotated[list[Id], Field(min_length=1, max_length=20)]
    action: Literal["confirm", "remove"]


# A decision is a row of `video_people` with `decided_by`: it replaces a guess or the other decision
# and keeps the row's source, photo count and evidence ("a decision freezes them"). A person who was
# not listed gets a row of source `human`. A row that already has the status is left alone (and not
# returned), so the journal and the counts hold only real changes.
_DECIDE_VIDEO_PEOPLE = """
INSERT INTO video_people AS vp (asset_id, person_id, source, status, decided_by, decided_at)
SELECT a, p, 'human', :status, :u, clock_timestamp()
FROM unnest(CAST(:aids AS bigint[])) AS a CROSS JOIN unnest(CAST(:pids AS bigint[])) AS p
WHERE CAST(:status AS text) <> 'removed' OR NOT EXISTS (
  SELECT 1 FROM faces f WHERE f.asset_id = a AND f.person_id = p AND f.person_status = 'confirmed')
ON CONFLICT ON CONSTRAINT video_people_pkey DO UPDATE
  SET status = EXCLUDED.status, decided_by = EXCLUDED.decided_by, decided_at = EXCLUDED.decided_at
  WHERE vp.status <> EXCLUDED.status
RETURNING vp.asset_id, vp.person_id
"""


@router.post("/assets/bulk-video-people", operation_id="bulkSetVideoPeople", **role("member"))
async def bulk_set_video_people(body: BulkVideoPeopleBody, user: User, engine: Engine) -> dict:
    aids = sorted(set(body.asset_ids))
    pids = sorted(set(body.person_ids))

    async def work(conn: AsyncConnection) -> dict:
        found = {
            r.id: r
            for r in await conn.execute(
                text(
                    f"SELECT a.id, a.asset_type, {hidden_asset('a')} AS hidden FROM assets a"
                    " WHERE a.id = ANY(CAST(:ids AS bigint[]))"
                ),
                {"ids": aids},
            )
        }
        lost = [i for i in aids if i not in found or found[i].hidden]
        if lost:
            raise ApiError(404, "not_found", "unknown or hidden video", {"asset_ids": lost})
        # Share-locked, so a merge cannot move a person between this check and the insert.
        people = {
            r.id: r.merged_into_id
            for r in await conn.execute(
                text(
                    "SELECT id, merged_into_id FROM persons WHERE id = ANY(CAST(:ids AS bigint[]))"
                    " ORDER BY id FOR SHARE"
                ),
                {"ids": pids},
            )
        }
        unknown = [i for i in pids if i not in people]
        if unknown:
            raise ApiError(404, "not_found", "unknown person", {"person_ids": unknown})
        photos = [i for i in aids if found[i].asset_type != "video"]
        if photos:
            raise ApiError(409, "not_a_video", "these are photos, not videos", {"asset_ids": photos})
        for pid in pids:
            if people[pid] is not None:
                root = (
                    await conn.execute(
                        text(
                            "WITH RECURSIVE up(id, next, depth) AS (SELECT id, merged_into_id, 0"
                            " FROM persons WHERE id = :id UNION ALL SELECT p.id, p.merged_into_id,"
                            " up.depth + 1 FROM up JOIN persons p ON p.id = up.next WHERE up.depth < 50)"
                            " SELECT id FROM up WHERE next IS NULL"
                        ),
                        {"id": pid},
                    )
                ).scalar_one_or_none()
                raise ApiError(
                    409, "person_merged", "this person was merged into another",
                    {"person_id": pid, "merged_into_id": root or people[pid]},
                )

        status = "confirmed" if body.action == "confirm" else "removed"
        change_id = await begin_change(
            conn, user.id, "video_people." + body.action, "asset", None, "video_people",
            {"videos": len(aids), "people": len(pids)},
        )
        # The lock of the background rule, so the two never interleave (before the first row is read).
        await conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('borrow_from_photos', 0))"))
        suggested: set[tuple[int, int]] = set()
        if status == "removed":  # a removal takes back the person's suggestions on the video's faces
            suggested = {
                (r.asset_id, r.person_id)
                for r in await conn.execute(
                    text(
                        "SELECT DISTINCT asset_id, person_id FROM faces WHERE person_status = 'suggested'"
                        " AND asset_id = ANY(CAST(:aids AS bigint[])) AND person_id = ANY(CAST(:pids AS bigint[]))"
                    ),
                    {"aids": aids, "pids": pids},
                )
            }
        rows = (
            await conn.execute(
                text(_DECIDE_VIDEO_PEOPLE),
                {"status": status, "u": user.id, "aids": aids, "pids": pids},
            )
        ).all()
        matched = len(aids) * len(pids)
        if not rows:
            await abandon_change(conn)
            return {"matched": matched, "changed": 0, "skipped": matched, "change_id": None}
        await end_change(conn)
        changed = {(r.asset_id, r.person_id) for r in rows}
        with_faces = sorted({a for a, _ in changed & suggested})  # suggestions taken back: `faces` too
        await publish_asset_changes(conn, sorted({a for a, _ in changed} - set(with_faces)), ["people"])
        await publish_asset_changes(conn, with_faces, ["people", "faces"])
        for person_id in sorted({r.person_id for r in rows}):
            await _announce_person(conn, person_id)
        return {
            "matched": matched, "changed": len(rows), "skipped": matched - len(rows), "change_id": change_id,
        }

    return await run_transaction(engine, work)


# ---------------------------------------------------------------- Faces

_FACE_COLUMNS = (
    "f.id, f.asset_id, f.x, f.y, f.w, f.h, f.video_ms, f.video_track, f.person_id, pe.name AS person_name,"
    " f.person_status,"
    " f.match_score, f.cluster_id, f.decided_by, f.revision"
)
# Faces of the active model on photos that are not hidden.
_FACE_FROM = (
    "FROM faces f JOIN assets a ON a.id = f.asset_id"
    " JOIN ai_models m ON m.id = f.model_id AND m.kind = 'face' AND m.is_active"
    " LEFT JOIN persons pe ON pe.id = f.person_id"
)
_FACE_VISIBLE = visible_asset("a")  # decisions: any photo that is not hidden, even if its files are gone


_FACE_LISTED = _listed("a")


def face_dict(row) -> dict:
    return {
        "id": row["id"],
        "asset_id": row["asset_id"],
        "box": {"x": row["x"], "y": row["y"], "w": row["w"], "h": row["h"]},
        "video_ms": row["video_ms"],
        "video_track": row["video_track"],
        "person_id": row["person_id"],
        "person_name": row["person_name"],
        "person_status": row["person_status"],
        "match_score": row["match_score"],
        "cluster_id": row["cluster_id"],
        "decided_by": row["decided_by"],
        "revision": row["revision"],
    }


@router.get("/faces", operation_id="listFaces", **role("member"))
async def list_faces(
    user: User,
    engine: Engine,
    person_id: Annotated[Id | None, Query()] = None,
    cluster_id: Annotated[Id | None, Query()] = None,
    asset_id: Annotated[Id | None, Query()] = None,
    status: PersonStatus | None = None,
    undecided: bool = False,
    ungrouped: bool = False,
    cursor: PageCursor = None,
    limit: PageLimit = 100,
) -> dict:
    if (person_id is None and cluster_id is None and asset_id is None and status is None
            and not ungrouped and not undecided):
        raise ApiError(422, "validation_failed", "give at least one condition")
    by_score = status == "suggested"
    fp = fingerprint("faces", person_id, cluster_id, asset_id, status, ungrouped, undecided)
    after = decode_cursor(cursor, fp, "text" if by_score else "none")
    where = [_FACE_LISTED]
    p: dict = {"lim": limit + 1}
    for column, name, value in (
        ("f.person_id", "person_id", person_id),
        ("f.cluster_id", "cluster_id", cluster_id),
        ("f.asset_id", "asset_id", asset_id),
        ("f.person_status", "status", status),
    ):
        if value is not None:
            where.append(f"{column} = :{name}")
            p[name] = value
    if ungrouped:  # faces on videos are never grouped: they are not "outside any group", they are left out
        where.append("f.cluster_id IS NULL AND f.video_ms IS NULL")
    if undecided:  # `none` and `suggested`: whoever carries a suggestion is still undecided
        where.append("f.decided_by IS NULL")
    if after is not None:
        if by_score:
            where.append("(coalesce(f.match_score, -1), f.id) < (CAST(:ck AS real), :cid)")
            try:
                p["ck"] = float(after[0]) if after[0] is not None else -1.0
            except ValueError:
                raise ApiError(422, "invalid_cursor", "the cursor is not valid") from None
        else:
            where.append("f.id < :cid")
        p["cid"] = after[1]
    order = "coalesce(f.match_score, -1) DESC, f.id DESC" if by_score else "f.id DESC"
    async with engine.connect() as conn:
        if cluster_id is not None:
            exists = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM face_clusters WHERE id = :c AND model_id = " + _ACTIVE_FACE_MODEL
                    ),
                    {"c": cluster_id},
                )
            ).first()
            if exists is None:
                raise ApiError(404, "not_found", "no such group; groups are replaced by regrouping")
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_FACE_COLUMNS} {_FACE_FROM} WHERE {' AND '.join(where)}"
                    f" ORDER BY {order} LIMIT :lim"
                ),
                p,
            )
        ).mappings().all()
    page = rows[:limit]
    more = len(rows) > limit
    next_cursor = None
    if more:
        key = repr(float(page[-1]["match_score"])) if by_score and page[-1]["match_score"] is not None else (
            "-1" if by_score else None
        )
        next_cursor = encode_cursor(fp, key, page[-1]["id"])
    return {"items": [face_dict(r) for r in page], "next_cursor": next_cursor}


_crop = crop_webp  # one rule for photos and videos (backend/core/facecrop.py); tests replace `_crop`


def _crop_cache_path(data_dir, face_id: int, revision: int, box, mtime_ns: int):
    """Local cache file of one crop; a changed box, revision or rebuilt preview gives a new name."""
    key = "|".join(map(str, (face_id, revision, *box, mtime_ns)))
    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    return data_dir / "facecrops" / digest[:2] / f"{face_id}.{digest}.webp"


def _cached_crop(cached, preview, box) -> bytes:
    try:
        body = cached.read_bytes()
        if body:
            return body
    except OSError:
        pass
    body = _crop(preview.read_bytes(), box)
    tmp = cached.with_name(f"{cached.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        cached.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(body)
        os.replace(tmp, cached)
    except OSError:
        pass  # the cache is an optimisation; serve the crop anyway
    finally:
        try:
            tmp.unlink()  # gone after a successful replace; left only on failure
        except OSError:
            pass
    return body


async def _video_face_image(id: int, request: Request, settings, row) -> Response:
    """The crop of a face on a video: the file the server kept when the face was stored; if it is gone,
    cut again from the playback copy at `video_ms` (and kept), or 404 `preview_not_ready`."""
    box = (row["x"], row["y"], row["w"], row["h"])
    etag = _etag("face", id, row["revision"], *box, row["video_ms"])
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if _not_modified(request, etag):
        return Response(status_code=304, headers=headers)
    content_hash = bytes(row["content_hash"])
    stored = videofaces.crop_path(settings.data_dir, content_hash, id)
    try:
        body = await asyncio.to_thread(stored.read_bytes)
    except OSError:
        body = b""
    if not body:
        copy = playback_path(settings.data_dir, content_hash)
        try:
            body = await asyncio.to_thread(videofaces.recut_crop, settings, copy, row["video_ms"], box)
        except FileNotFoundError:
            raise ApiError(404, "preview_not_ready", "the playback copy is not ready") from None
        except (VideoToolMissing, VideoTimeout, videofaces.CannotSample, OSError) as exc:
            raise ApiError(404, "image_unreadable", "the face cannot be cut from the video") from exc
        await asyncio.to_thread(videofaces.store_crop, stored, body)
    return Response(body, media_type="image/webp", headers=headers)


@router.get("/faces/{id}/image", operation_id="getFaceImage", **role("member"))
async def get_face_image(
    id: PathId, request: Request, engine: Engine, settings: Config, user: User
) -> Response:
    from backend.core.previews import preview_path

    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    f"SELECT f.x, f.y, f.w, f.h, f.revision, f.video_ms, a.content_hash {_FACE_FROM}"
                    f" WHERE f.id = :id AND {_FACE_VISIBLE}"
                ),
                {"id": id},
            )
        ).mappings().first()
    if row is None:
        raise ApiError(404, "not_found", "no such face")
    if row["video_ms"] is not None:
        return await _video_face_image(id, request, settings, row)
    path = preview_path(settings.data_dir, bytes(row["content_hash"]), "preview")
    try:
        stat = path.stat()
    except FileNotFoundError:
        raise ApiError(404, "preview_not_ready", "the preview is not there") from None
    etag = _etag("face", id, row["revision"], row["x"], row["y"], row["w"], row["h"], stat.st_mtime_ns)
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if _not_modified(request, etag):
        return Response(status_code=304, headers=headers)
    cached = _crop_cache_path(
        settings.data_dir, id, row["revision"], (row["x"], row["y"], row["w"], row["h"]), stat.st_mtime_ns
    )
    try:
        body = await asyncio.to_thread(_cached_crop, cached, path, (row["x"], row["y"], row["w"], row["h"]))
    except FileNotFoundError:
        raise ApiError(404, "preview_not_ready", "the preview is not there") from None
    except OSError as exc:
        raise ApiError(404, "image_unreadable", "the preview cannot be read") from exc
    return Response(body, media_type="image/webp", headers=headers)


# ---------------------------------------------------------------- Decisions


class Decision(Body):
    face_id: Id
    revision: Revision
    action: Literal["confirm", "reject", "ignore", "not_a_face", "clear"]
    person_id: Id | None = None

    @model_validator(mode="after")
    def _person(self):
        if self.action in ("confirm", "reject") and self.person_id is None:
            raise ValueError(f"{self.action} needs person_id")
        if self.action not in ("confirm", "reject") and self.person_id is not None:
            raise ValueError(f"{self.action} takes no person_id")
        return self


class DecideFacesBody(Body):
    decisions: Annotated[list[Decision], Field(min_length=1, max_length=500)]


async def _load_face(conn: AsyncConnection, face_id: int) -> dict:
    row = (
        await conn.execute(
            text(f"SELECT {_FACE_COLUMNS} {_FACE_FROM} WHERE f.id = :id"), {"id": face_id}
        )
    ).mappings().one()
    return face_dict(row)


async def _decide_one(conn: AsyncConnection, user_id: int, d: Decision, touched: dict) -> dict:
    face = (
        await conn.execute(
            text(
                f"SELECT f.id, f.asset_id, f.revision, f.person_id, f.person_status, f.video_ms {_FACE_FROM}"
                f" WHERE f.id = :id AND {_FACE_VISIBLE} FOR UPDATE OF f"
            ),
            {"id": d.face_id},
        )
    ).mappings().first()
    if face is None:
        return {"face_id": d.face_id, "result": "not_found"}
    if face["revision"] != d.revision:
        current = await _load_face(conn, d.face_id)
        return {"face_id": d.face_id, "result": "revision_conflict", "face": current}
    if d.person_id is not None:
        person = (
            await conn.execute(
                text("SELECT merged_into_id FROM persons WHERE id = :id FOR SHARE"), {"id": d.person_id}
            )
        ).mappings().first()
        if person is None:
            return {"face_id": d.face_id, "result": "not_found"}
        if person["merged_into_id"] is not None:
            return {"face_id": d.face_id, "result": "person_merged"}
    old_person = face["person_id"]
    params = {"id": d.face_id, "p": d.person_id, "u": user_id}
    if d.action == "confirm":
        await conn.execute(
            text(
                "UPDATE faces SET person_id = :p, person_status = 'confirmed', match_score = NULL,"
                " decided_by = :u, decided_at = clock_timestamp() WHERE id = :id"
            ),
            params,
        )
        touched["people"].add(d.person_id)
        touched["suggest_people"].add(d.person_id)
    elif d.action in ("ignore", "not_a_face"):
        status = "ignored" if d.action == "ignore" else "not_a_face"
        await conn.execute(
            text(
                "UPDATE faces SET person_id = NULL, person_status = :s, match_score = NULL,"
                " decided_by = :u, decided_at = clock_timestamp() WHERE id = :id"
            ),
            {**params, "s": status},
        )
    else:  # reject and clear both return the face to "no decision" where it named that person
        if d.action == "reject":
            await conn.execute(
                text(
                    "INSERT INTO face_rejections (face_id, person_id, decided_by) VALUES (:id, :p, :u)"
                    " ON CONFLICT (face_id, person_id) DO NOTHING"
                ),
                params,
            )
        if d.action == "clear" or old_person == d.person_id:
            await conn.execute(
                text(
                    "UPDATE faces SET person_id = NULL, person_status = 'none', match_score = NULL,"
                    " decided_by = NULL, decided_at = NULL WHERE id = :id"
                ),
                params,
            )
        if d.person_id is not None:
            touched["people"].add(d.person_id)
        touched["suggest_assets"].add(face["asset_id"])
    if old_person is not None and old_person != d.person_id:
        touched["people"].add(old_person)
    touched["assets"].add(face["asset_id"])
    if face["video_ms"] is not None:  # the triggers changed the video's people too
        touched["video_assets"].add(face["asset_id"])
    return {"face_id": d.face_id, "result": "applied", "face": await _load_face(conn, d.face_id)}


async def _follow_up(conn: AsyncConnection, user_id: int, touched: dict, *, groups: bool = True) -> None:
    for person_id in sorted(touched["suggest_people"]):
        await enqueue(
            conn, "suggest_people", f"person:{person_id}", payload={"person_id": person_id},
            created_by=user_id,
        )
    for asset_id in sorted(touched["suggest_assets"]):
        await enqueue(conn, "suggest_people", f"asset:{asset_id}", asset_id, created_by=user_id)
    for person_id in sorted(touched["people"]):
        await _announce_person(conn, person_id)
    videos = touched["video_assets"]
    await publish_asset_changes(conn, sorted(touched["assets"] - videos), ["faces"])
    await publish_asset_changes(conn, sorted(videos), ["faces", "people"])
    if groups:  # the suggested names of the groups; one job, a few seconds after the first decision
        await queue_group_suggestions(conn, user_id)


def _touched() -> dict:
    return {
        "people": set(), "assets": set(), "video_assets": set(), "suggest_people": set(), "suggest_assets": set(),
    }


@router.post("/faces/decisions", operation_id="decideFaces", **role("member"))
async def decide_faces(body: DecideFacesBody, user: User, engine: Engine) -> dict:
    async def work(conn: AsyncConnection) -> dict:
        touched = _touched()  # rebuilt for each try
        results = []
        for d in body.decisions:
            try:
                async with conn.begin_nested():  # a failed item leaves the others alone
                    results.append(await _decide_one(conn, user.id, d, touched))
            except DBAPIError as exc:
                if is_retryable(exc):  # cancelled by the database: run the whole transaction again
                    raise
                results.append({"face_id": d.face_id, "result": "person_merged"})
        applied = sum(1 for r in results if r["result"] == "applied")
        if applied:
            await _follow_up(conn, user.id, touched)
            await audit(
                conn, user.id, "faces.decide", "face", None, {"applied": applied, "count": len(results)}
            )
        return {"results": results}

    return await run_transaction(engine, work)


# ---------------------------------------------------------------- Groups

# A group "has a suggestion" if its match face is still confirmed, as a person who was not merged
# (the same condition in the list, in its order and in its cursor).
_HAS_SUGGESTION = "(mf.id IS NOT NULL AND mp.id IS NOT NULL)"
_GROUPS_SQL = f"""
SELECT g.id, g.face_count, g.photo_count, g.match_score, mp.id AS person_id, mp.name AS person_name,
  {_HAS_SUGGESTION} AS has_suggestion, ARRAY(
    SELECT sf.id FROM faces sf JOIN assets sa ON sa.id = sf.asset_id
    WHERE sf.cluster_id = g.id AND sf.decided_by IS NULL AND {_listed('sa')}
    ORDER BY sf.detection_score DESC, sf.id LIMIT 9) AS sample_face_ids
FROM (
  SELECT c.id, c.match_face_id, c.match_score, count(*) AS face_count,
    count(DISTINCT f.asset_id) FILTER (WHERE f.model_id = {_ACTIVE_FACE_MODEL} AND EXISTS (
      SELECT 1 FROM asset_files pf WHERE pf.asset_id = f.asset_id
      AND pf.status = 'present' AND {visible_file('pf')})) AS photo_count
  FROM face_clusters c JOIN faces f ON f.cluster_id = c.id AND f.decided_by IS NULL
    JOIN assets a ON a.id = f.asset_id
  WHERE c.model_id = {_ACTIVE_FACE_MODEL} AND {_listed('a')}
  GROUP BY c.id HAVING count(*) >= 2) g
  LEFT JOIN faces mf ON mf.id = g.match_face_id AND mf.person_status = 'confirmed'
    AND mf.model_id = {_ACTIVE_FACE_MODEL}
  LEFT JOIN persons mp ON mp.id = mf.person_id AND mp.merged_into_id IS NULL
"""


def _group_cursor_key(row) -> str:
    """`s:<score>` while groups with a suggestion come, then `n:<face count>`."""
    if row["has_suggestion"]:
        return "s:" + repr(float(row["match_score"]))
    return f"n:{row['face_count']}"


@router.get("/face-clusters", operation_id="listFaceClusters", **role("member"))
async def list_face_clusters(
    user: User, engine: Engine, cursor: PageCursor = None, limit: PageLimit = 100
) -> dict:
    fp = fingerprint("face-clusters", 2)
    after = decode_cursor(cursor, fp, "text")
    where, p = "", {"lim": limit + 1}
    if after is not None:
        bad = ApiError(422, "invalid_cursor", "the cursor is not valid")
        part, _, raw = str(after[0]).partition(":")
        try:
            key = float(raw) if part == "s" else int(raw)
        except ValueError:
            raise bad from None
        if part == "s":  # the rest of the groups with a suggestion, then all groups without one
            where = (
                f" WHERE NOT {_HAS_SUGGESTION} OR g.match_score < CAST(:ck AS real)"
                " OR (g.match_score = CAST(:ck AS real) AND g.id > :cid)"
            )
        elif part == "n":
            where = (
                f" WHERE NOT {_HAS_SUGGESTION} AND (g.face_count < :ck"
                " OR (g.face_count = :ck AND g.id > :cid))"
            )
        else:
            raise bad
        p.update(ck=key, cid=after[1])
    sql = _GROUPS_SQL
    if after is None:  # one statement: the count is over the same rows as the page (no WHERE yet)
        sql = sql.replace(
            f"{_HAS_SUGGESTION} AS has_suggestion,",
            f"{_HAS_SUGGESTION} AS has_suggestion,"
            f" (count(*) FILTER (WHERE {_HAS_SUGGESTION}) OVER ()) AS suggested_total,", 1)
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    f"{sql}{where} ORDER BY {_HAS_SUGGESTION} DESC,"
                    f" CASE WHEN {_HAS_SUGGESTION} THEN g.match_score END DESC NULLS LAST,"
                    f" CASE WHEN {_HAS_SUGGESTION} THEN NULL ELSE g.face_count END DESC NULLS LAST, g.id"
                    " LIMIT :lim"
                ),
                p,
            )
        ).mappings().all()
    page = rows[:limit]
    extra = {}
    if after is None:
        extra["suggested_total"] = int(rows[0]["suggested_total"]) if rows else 0
    return {
        **extra,
        "items": [
            {
                "id": r["id"], "face_count": r["face_count"], "photo_count": r["photo_count"],
                "sample_face_ids": list(r["sample_face_ids"]),
                "suggestion": (
                    {"person_id": r["person_id"], "person_name": r["person_name"],
                     "score": float(r["match_score"])}
                    if r["has_suggestion"] else None
                ),
            }
            for r in page
        ],
        "next_cursor": (
            encode_cursor(fp, _group_cursor_key(page[-1]), page[-1]["id"]) if len(rows) > limit else None
        ),
    }


class ClusterDecisionBody(Body):
    action: Literal["confirm", "reject", "ignore"]
    person_id: Id | None = None
    exclude_face_ids: Annotated[list[Id], Field(max_length=1000)] | None = None
    include_rejected: bool = False

    @model_validator(mode="after")
    def _person(self):
        if self.action in ("confirm", "reject") and self.person_id is None:
            raise ValueError(f"{self.action} needs person_id")
        if self.action == "ignore" and self.person_id is not None:
            raise ValueError("ignore takes no person_id")
        if self.include_rejected and self.action != "confirm":
            raise ValueError("include_rejected goes with confirm")
        return self


# The undecided faces of a group with what a decision for one person needs to know. `rn` ranks the
# faces of one photo that could be named (nearest to the group's mean first, then the lower ID).
_GROUP_FACES_SQL = f"""
WITH m AS (
  SELECT f.id, f.asset_id, f.person_id, f.person_status, f.embedding,
    (f.id = ANY(CAST(:ex AS bigint[]))) AS excluded,
    EXISTS (SELECT 1 FROM face_rejections r WHERE r.face_id = f.id AND r.person_id = :p) AS rejected,
    EXISTS (SELECT 1 FROM faces o WHERE o.asset_id = f.asset_id AND o.person_id = :p
            AND o.person_status = 'confirmed') AS elsewhere
  FROM faces f JOIN assets a ON a.id = f.asset_id
  WHERE f.cluster_id = :c AND f.decided_by IS NULL AND {_FACE_VISIBLE}),
mean AS (SELECT avg(embedding) AS v FROM m)
SELECT m.id, m.asset_id, m.person_id, m.person_status, m.excluded, m.rejected, m.elsewhere,
  row_number() OVER (PARTITION BY m.asset_id, (NOT m.excluded AND (CAST(:inc AS boolean) OR NOT m.rejected)
      AND NOT m.elsewhere) ORDER BY m.embedding <=> (SELECT v FROM mean), m.id) AS rn
FROM m ORDER BY m.id
"""


@router.post("/face-clusters/{id}/decision", operation_id="decideFaceCluster", **role("member"))
async def decide_face_cluster(id: PathId, body: ClusterDecisionBody, user: User, engine: Engine) -> dict:
    from backend.ai.suggest import match_min

    async def work(conn: AsyncConnection) -> dict:
        touched = _touched()  # rebuilt for each try
        cluster = (
            await conn.execute(
                text(
                    "SELECT id FROM face_clusters WHERE id = :id AND model_id = "
                    + _ACTIVE_FACE_MODEL
                    + " FOR UPDATE"
                ),
                {"id": id},
            )
        ).first()
        if cluster is None:
            raise ApiError(404, "not_found", "no such group; groups are replaced by regrouping")
        if body.action in ("confirm", "reject"):
            # NO KEY UPDATE: two group decisions for one person cannot both name a face on one photo
            lock = "FOR NO KEY UPDATE" if body.action == "confirm" else "FOR SHARE"
            person = (
                await conn.execute(
                    text(f"SELECT merged_into_id FROM persons WHERE id = :id {lock}"), {"id": body.person_id}
                )
            ).mappings().first()
            if person is None:
                raise ApiError(404, "not_found", "no such person")
            if person["merged_into_id"] is not None:
                raise ApiError(409, "person_merged", "this person was merged into another")
        await conn.execute(
            text(
                "SELECT f.id FROM faces f JOIN assets a ON a.id = f.asset_id"
                " WHERE f.cluster_id = :c AND f.decided_by IS NULL"
                f" AND {_FACE_VISIBLE} ORDER BY f.id FOR UPDATE OF f"
            ),
            {"c": id},
        )
        faces = (
            await conn.execute(
                text(_GROUP_FACES_SQL),
                {"c": id, "ex": body.exclude_face_ids or [], "p": body.person_id,
                 "inc": body.include_rejected},
            )
        ).mappings().all()
        if body.action == "confirm":
            # Left out: refused faces (unless include_rejected), a photo where the person is already
            # confirmed on another face, and all but the best face of one photo.
            take = [
                f for f in faces
                if not f["excluded"] and (body.include_rejected or not f["rejected"])
                and not f["elsewhere"] and f["rn"] == 1
            ]
        elif body.action == "reject":
            take = [f for f in faces if not f["excluded"] and not f["rejected"]]
        else:
            take = [f for f in faces if not f["excluded"]]
        ids = [f["id"] for f in take]
        if take and body.action != "reject":
            if body.action == "confirm":
                sql = (
                    "UPDATE faces SET person_id = :p, person_status = 'confirmed', match_score = NULL,"
                    " decided_by = :u, decided_at = clock_timestamp() WHERE id = ANY(CAST(:ids AS bigint[]))"
                )
                touched["people"].add(body.person_id)
                touched["suggest_people"].add(body.person_id)
            else:
                sql = (
                    "UPDATE faces SET person_id = NULL, person_status = 'ignored', match_score = NULL,"
                    " decided_by = :u, decided_at = clock_timestamp() WHERE id = ANY(CAST(:ids AS bigint[]))"
                )
            await conn.execute(text(sql), {"p": body.person_id, "u": user.id, "ids": ids})
            touched["assets"].update(f["asset_id"] for f in take)
            touched["people"].update(f["person_id"] for f in take if f["person_id"] is not None)
            await _follow_up(conn, user.id, touched, groups=body.action == "confirm")
            await audit(
                conn, user.id, "face_cluster.decide", "face_cluster", id,
                {"action": body.action, "faces": len(take)},
            )
        elif body.action == "reject":
            # "Not this person": stored for each face, so it also holds after regrouping. Their own
            # suggestions of this person go too (also on faces that were refused before).
            if take:
                await conn.execute(
                    text(
                        "INSERT INTO face_rejections (face_id, person_id, decided_by)"
                        " SELECT x, :p, :u FROM unnest(CAST(:ids AS bigint[])) AS x"
                        " ON CONFLICT (face_id, person_id) DO NOTHING"
                    ),
                    {"p": body.person_id, "u": user.id, "ids": ids},
                )
            lost = [f for f in faces if not f["excluded"] and f["person_status"] == "suggested"
                    and f["person_id"] == body.person_id]
            if lost:
                await conn.execute(
                    text(
                        "UPDATE faces SET person_id = NULL, person_status = 'none', match_score = NULL"
                        " WHERE id = ANY(CAST(:ids AS bigint[]))"
                    ),
                    {"ids": [f["id"] for f in lost]},
                )
                touched["assets"].update(f["asset_id"] for f in lost)
                touched["suggest_assets"].update(f["asset_id"] for f in lost)
                touched["people"].add(body.person_id)
            if take or lost:
                await _follow_up(conn, user.id, touched, groups=False)
                # the group's next best suggestion (or none), before the answer: one group, a few ms
                changed = (
                    await conn.execute(
                        text("SELECT suggest_face_clusters(CAST(:m AS real), :c)"),
                        {"m": match_min(), "c": id},
                    )
                ).scalar_one()
                if changed:
                    await publish(conn, "face_cluster_suggestions.changed", {"changed_count": changed})
                await audit(conn, user.id, "face_cluster.decide", "face_cluster", id,
                            {"action": "reject", "faces": len(take)})
        return {
            "matched": len(faces),
            "changed": len(take),
            "skipped": len(faces) - len(take),
            "change_id": None,
        }

    return await run_transaction(engine, work)
