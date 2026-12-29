"""Assets: browse, timeline, detail, image bytes, my rating and favourite."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.api.common import (
    Body,
    Id,
    PathId,
    decode_cursor_dir,
    encode_cursor,
    fingerprint,
    hidden_asset,
    visible_asset,
)
from backend.api.errors import ApiError
from backend.api.filters import (
    SORTS,
    SUMMARY_COLUMNS,
    SUMMARY_JOIN,
    AssetFilter,
    SortName,
    build_where,
    keyset,
    order_by,
    summary_dict,
)
from backend.api.guard import Config, CurrentUser, Engine, User, new_router, role
from backend.core.jobs import enqueue
from backend.core.previews import PreviewError, preview_path, render_full_jpeg
from backend.core.serialize import iso, local_iso
from backend.core.visibility import visible_file

router = new_router()
_full_slot = asyncio.Semaphore(1)  # one full-size render at a time


class AssetStart(Body):
    """Where the first page begins: exactly one of the three forms."""

    period: Annotated[str, Field(pattern=r"^(18|19|20|21)\d{2}(-\d{2}(-\d{2})?)?$")] | None = None
    asset_id: Id | None = None
    at: Literal["undated", "end"] | None = None

    @model_validator(mode="after")
    def _one(self):
        if sum(v is not None for v in (self.period, self.asset_id, self.at)) != 1:
            raise ValueError("give exactly one of period, asset_id, at")
        return self


class QueryBody(Body):
    filter: AssetFilter = Field(default_factory=AssetFilter)
    sort: SortName = "taken_desc"
    start: AssetStart | None = None
    cursor: str | None = Field(default=None, max_length=2000)
    limit: Annotated[int, Field(ge=1, le=500)] = 200


def _period_range(period: str) -> tuple[datetime, datetime]:
    """[from, to) of a year, month or day; a date that does not exist is 422."""
    parts = [int(x) for x in period.split("-")]
    try:
        if len(parts) == 1:
            lo = datetime(parts[0], 1, 1)
            hi = datetime(parts[0] + 1, 1, 1)
        elif len(parts) == 2:
            lo = datetime(parts[0], parts[1], 1)
            hi = datetime(parts[0] + (parts[1] == 12), parts[1] % 12 + 1, 1)
        else:
            lo = datetime(*parts)
            hi = lo + timedelta(days=1)
    except (ValueError, OverflowError):
        raise ApiError(422, "validation_failed", "no such date") from None
    return lo, hi


class TimelineBody(Body):
    filter: AssetFilter = Field(default_factory=AssetFilter)
    group_by: Literal["year", "month", "day"]


class MyStateBody(Body):
    rating: Annotated[int, Field(ge=1, le=5)] | None
    is_favourite: bool


@router.post("/assets/query", operation_id="queryAssets", **role("member"))
async def query_assets(body: QueryBody, user: User, engine: Engine) -> dict:
    spec = SORTS[body.sort]
    if body.sort == "set_order" and body.filter.set_id is None:
        raise ApiError(422, "validation_failed", "set_order needs the set_id filter")
    start = body.start
    if start is not None:
        if body.cursor is not None:
            raise ApiError(422, "validation_failed", "start and cursor cannot be combined")
        if (start.period is not None or start.at == "undated") and not spec.nullable:
            raise ApiError(422, "validation_failed", "this start needs a sort by date")
    period = _period_range(start.period) if start is not None and start.period else None
    fp = fingerprint(body.filter.model_dump(mode="json", exclude_defaults=True), body.sort, user.id)
    got = decode_cursor_dir(body.cursor, fp, spec.kind)
    limit = body.limit
    async with engine.connect() as conn:
        where, p = await build_where(
            conn, body.filter, user, ordered_by_set=body.sort == "set_order"
        )
        p["lim"] = limit + 1

        async def read(conds: list[str], backwards: bool, n: int = limit + 1):
            p["lim"] = n
            sql = (
                f"SELECT {SUMMARY_COLUMNS}, {spec.expr} AS sort_key FROM assets a {spec.join}"
                f" {SUMMARY_JOIN} WHERE {' AND '.join(where + conds) or 'true'}"
                f" ORDER BY {order_by(spec, backwards=backwards)} LIMIT :lim"
            )
            return (await conn.execute(text(sql), p)).mappings().all()

        async def has_before(row) -> bool:
            before = keyset(spec, (row["sort_key"], row["id"]), p, backwards=True)
            return bool(await read([before] if before else [], True, 1))

        backwards, from_start = False, start is not None
        conds: list[str] = []
        if got is not None:
            key, cid, direction = got
            backwards = direction == "b"
            after = keyset(spec, (key, cid), p, backwards=backwards)
            conds = [after] if after else []
        elif start is not None and start.asset_id is not None:
            p["start_id"] = start.asset_id
            row = (
                await conn.execute(
                    text(
                        f"SELECT {spec.expr} AS sort_key FROM assets a {spec.join} {SUMMARY_JOIN}"
                        f" WHERE {' AND '.join(where + ['a.id = :start_id'])}"
                    ),
                    p,
                )
            ).first()
            if row is None:
                raise ApiError(404, "asset_not_in_list", "the list does not contain this photo")
            conds = [keyset(spec, (row.sort_key, start.asset_id), p, inclusive=True)]
        elif start is not None and start.period is not None:
            lo, hi = period
            if spec.desc:
                p["period_to"] = hi
                conds = ["(a.taken_at < :period_to OR a.taken_at IS NULL)"]
            else:
                p["period_from"] = lo
                conds = ["(a.taken_at >= :period_from OR a.taken_at IS NULL)"]
        elif start is not None and start.at == "undated":
            conds = ["a.taken_at IS NULL"]
        elif start is not None:  # at: end
            backwards = True
        rows = await read(conds, backwards)
        if not rows and start is not None and not backwards:
            backwards, conds = True, []  # nothing at or after the start: the last page
            rows = await read(conds, backwards)
        more = len(rows) > limit
        page = rows[:limit]
        if backwards:
            page.reverse()
        prev_cursor = next_cursor = None
        if page:
            first, last = page[0], page[-1]
            fwd = encode_cursor(fp, last["sort_key"], last["id"])
            back = encode_cursor(fp, first["sort_key"], first["id"], "b")
            if backwards:
                # Came from the page after it, unless the page is the end of a start.
                next_cursor = None if from_start and got is None else fwd
                prev_cursor = back if more else None
            else:
                next_cursor = fwd if more else None
                if got is not None:
                    prev_cursor = back
                elif from_start:
                    prev_cursor = back if await has_before(first) else None
    return {
        "items": [summary_dict(r) for r in page],
        "next_cursor": next_cursor,
        "prev_cursor": prev_cursor,
    }


_PERIOD = {"year": "YYYY", "month": "YYYY-MM", "day": "YYYY-MM-DD"}


@router.post("/assets/timeline", operation_id="getTimeline", **role("member"))
async def get_timeline(body: TimelineBody, user: User, engine: Engine) -> dict:
    fmt = _PERIOD[body.group_by]  # a constant, never client text
    async with engine.connect() as conn:
        where, p = await build_where(conn, body.filter, user)
        cond = " AND ".join(where) or "true"
        rows = (
            await conn.execute(
                text(
                    f"SELECT to_char(a.taken_at, '{fmt}') AS period, count(*) AS count,"
                    " count(*) FILTER (WHERE a.asset_type = 'video') AS video_count,"
                    " (array_agg(a.id ORDER BY a.taken_at DESC, a.id DESC))[1] AS cover"
                    f" FROM assets a {SUMMARY_JOIN} WHERE {cond} AND a.taken_at IS NOT NULL"
                    " GROUP BY 1 ORDER BY 1 DESC"
                ),
                p,
            )
        ).mappings().all()
        undated = (
            await conn.execute(
                text(
                    "SELECT count(*) AS n, count(*) FILTER (WHERE a.asset_type = 'video') AS videos"
                    f" FROM assets a {SUMMARY_JOIN} WHERE {cond} AND a.taken_at IS NULL"
                ),
                p,
            )
        ).one()
    return {
        "buckets": [
            {
                "period": r["period"],
                "count": r["count"],
                "video_count": r["video_count"],
                "cover_asset_id": r["cover"],
            }
            for r in rows
        ],
        "undated_count": undated.n,
        "undated_video_count": undated.videos,
    }


# ---- One asset

_ROTATION = {1: 0, 6: 90, 3: 180, 8: 270}  # EXIF orientation of a video to degrees clockwise

_PLACES_SQL = """
WITH RECURSIVE up(root, pid, depth) AS (
  SELECT p.id, p.parent_id, 1 FROM places p WHERE p.id = ANY(CAST(:ids AS bigint[]))
  UNION ALL
  SELECT up.root, p.parent_id, up.depth + 1 FROM up JOIN places p ON p.id = up.pid
  WHERE up.depth < 10)
SELECT p.id, p.kind, p.name, p.name_he, p.lat, p.lon, p.revision,
  coalesce((SELECT string_agg(pp.name, ', ' ORDER BY up.depth)
            FROM up JOIN places pp ON pp.id = up.pid WHERE up.root = p.id), '') AS context
FROM places p WHERE p.id = ANY(CAST(:ids AS bigint[]))
"""


async def _places(conn: AsyncConnection, ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    rows = await conn.execute(text(_PLACES_SQL), {"ids": sorted(set(ids))})
    return {r["id"]: dict(r) for r in rows.mappings()}


def _evidence_ids(evidence) -> list[int]:
    ids = evidence.get("asset_ids") if isinstance(evidence, dict) else None
    if not isinstance(ids, list):
        return []
    return [i for i in ids if isinstance(i, int) and not isinstance(i, bool)][:10]


async def load_asset_detail(
    conn: AsyncConnection, asset_id: int, user: CurrentUser, *, latest: bool = True
) -> dict:
    """With `latest`, a hidden photo is 404 and hidden files and photos are left out of the answer."""
    user_id = user.id
    a = (
        await conn.execute(
            text(
                f"SELECT {SUMMARY_COLUMNS}, a.revision, a.content_hash, a.byte_size, a.mime_type,"
                " a.camera_make, a.camera_model, a.lens_model, a.iso, a.f_number,"
                " a.exposure_seconds, a.focal_length_mm, a.taken_source, a.lat, a.lon,"
                " a.location_is_approximate, a.location_source, a.place_id,"
                " a.derived_from_id, a.derivation_kind, a.replaces_id,"
                " a.orientation, a.video_codec, a.audio_codec"
                f" FROM assets a {SUMMARY_JOIN} WHERE a.id = :id"
            ),
            {"id": asset_id, "uid": user_id},
        )
    ).mappings().first()
    if a is None:
        raise ApiError(404, "not_found", "no such photo")
    p = {"id": asset_id}
    if latest and (
        await conn.execute(text(f"SELECT {hidden_asset('a')} FROM assets a WHERE a.id = :id"), p)
    ).scalar_one():
        raise ApiError(404, "not_found", "no such photo")
    # Photos linked to this one that are hidden do not exist for the client (`latest`).
    ok_a = "AND " + visible_asset("x") if latest else ""

    suggestions = (
        await conn.execute(
            text(
                "SELECT id, place_id, source, confidence, evidence FROM asset_locations"
                " WHERE asset_id = :id AND status = 'suggested' ORDER BY id LIMIT 50"
            ),
            p,
        )
    ).mappings().all()
    places = await _places(
        conn,
        [s["place_id"] for s in suggestions] + ([a["place_id"]] if a["place_id"] else []),
    )

    location = None
    if a["lat"] is not None:
        location = {
            "lat": a["lat"],
            "lon": a["lon"],
            "is_approximate": bool(a["location_is_approximate"]),
            "source": a["location_source"],
            "place": places.get(a["place_id"]),
        }

    async def many(sql: str) -> list:
        return (await conn.execute(text(sql), p)).mappings().all()

    files = await many(
        "SELECT id, source_id, root, folder_id, file_name, relative_path, status, revision FROM asset_files"
        f" WHERE asset_id = :id {'AND ' + visible_file(None) if latest else ''} ORDER BY id LIMIT 200"
    )
    tags = await many(
        "SELECT t.id AS tag_id, t.name, t.kind, x.source, x.status, x.confidence, x.decided_by"
        " FROM asset_tags x JOIN tags t ON t.id = x.tag_id"
        " WHERE x.asset_id = :id AND x.status <> 'rejected' ORDER BY t.name LIMIT 500"
    )
    faces = await many(
        "SELECT f.id, f.asset_id, f.x, f.y, f.w, f.h, f.video_ms, f.video_track, f.person_id,"
        " pe.name AS person_name, f.person_status, f.match_score, f.cluster_id, f.decided_by, f.revision"
        " FROM faces f LEFT JOIN persons pe ON pe.id = f.person_id"
        " WHERE f.asset_id = :id ORDER BY f.video_ms, f.id LIMIT 300"
    )
    video_people = (
        await many(
            "SELECT vp.person_id, pe.name AS person_name, vp.status, vp.source, vp.photo_count,"
            " vp.evidence_asset_ids, vp.decided_by, vp.decided_at"
            " FROM video_people vp JOIN persons pe ON pe.id = vp.person_id"
            " WHERE vp.asset_id = :id AND vp.status <> 'removed'"
            " ORDER BY (vp.status = 'confirmed') DESC, pe.search_key, vp.person_id LIMIT 100"
        )
        if a["asset_type"] == "video"
        else []
    )
    descriptions = await many(
        "SELECT d.id, d.source, d.language, d.body, d.status, d.decided_by, d.revision,"
        " m.provider, m.name AS model_name, m.version AS model_version"
        " FROM asset_descriptions d LEFT JOIN ai_models m ON m.id = d.model_id"
        " WHERE d.asset_id = :id AND d.status <> 'rejected'"
        " ORDER BY (d.source = 'human') DESC, d.id LIMIT 50"
    )
    derived = await many(
        f"SELECT x.id FROM assets x WHERE x.derived_from_id = :id {ok_a} ORDER BY x.id LIMIT 200"
    )
    replaced_by = await many(
        f"SELECT x.id FROM assets x WHERE x.replaces_id = :id {ok_a} ORDER BY x.id LIMIT 200"
    )
    hidden_links: set[int] = set()
    linked = [i for i in (a["derived_from_id"], a["replaces_id"]) if i is not None]
    if latest and linked:
        hidden_links = set(
            (
                await conn.execute(
                    text(
                        f"SELECT x.id FROM assets x WHERE x.id = ANY(CAST(:ids AS bigint[]))"
                        f" AND {hidden_asset('x')}"
                    ),
                    {"ids": linked},
                )
            ).scalars()
        )
    source_hidden = a["derived_from_id"] in hidden_links
    replaces_hidden = a["replaces_id"] in hidden_links
    set_ids = (
        await conn.execute(
            text(
                "SELECT s.id FROM set_items i JOIN sets s ON s.id = i.set_id"
                " WHERE i.asset_id = :id AND s.deleted_at IS NULL"
                " ORDER BY s.id LIMIT 200"
            ),
            {"id": asset_id},
        )
    ).scalars().all()

    return {
        **summary_dict(a),
        "revision": a["revision"],
        "content_hash": bytes(a["content_hash"]).hex(),
        "byte_size": a["byte_size"],
        "mime_type": a["mime_type"],
        "camera": {
            "make": a["camera_make"],
            "model": a["camera_model"],
            "lens": a["lens_model"],
            "iso": a["iso"],
            "f_number": a["f_number"],
            "exposure_seconds": a["exposure_seconds"],
            "focal_length_mm": a["focal_length_mm"],
        },
        "video": None
        if a["asset_type"] != "video"
        else {
            "duration_ms": a["duration_ms"],
            "video_codec": a["video_codec"],
            "audio_codec": a["audio_codec"],
            "rotation": _ROTATION.get(a["orientation"], 0),
        },
        "taken_source": a["taken_source"],
        "location": location,
        "location_suggestions": [
            {
                "id": s["id"],
                "asset_id": asset_id,
                "taken_at": local_iso(a["taken_at"]),
                "place": places[s["place_id"]],
                "source": s["source"],
                "confidence": s["confidence"],
                "evidence_asset_ids": _evidence_ids(s["evidence"]),
            }
            for s in suggestions
        ],
        "files": [dict(f) for f in files],
        "tags": [dict(t) for t in tags],
        "faces": [
            {
                "id": f["id"],
                "asset_id": f["asset_id"],
                "box": {"x": f["x"], "y": f["y"], "w": f["w"], "h": f["h"]},
                "video_ms": f["video_ms"],
                "video_track": f["video_track"],
                "person_id": f["person_id"],
                "person_name": f["person_name"],
                "person_status": f["person_status"],
                "match_score": f["match_score"],
                "cluster_id": f["cluster_id"],
                "decided_by": f["decided_by"],
                "revision": f["revision"],
            }
            for f in faces
        ],
        "video_people": [
            {
                "person_id": v["person_id"],
                "person_name": v["person_name"],
                "status": v["status"],
                "source": v["source"],
                "photo_count": v["photo_count"],
                "evidence_asset_ids": list(v["evidence_asset_ids"]),
                "decided_by": v["decided_by"],
                "decided_at": iso(v["decided_at"]),
            }
            for v in video_people
        ],
        "descriptions": [
            {
                "id": d["id"],
                "source": d["source"],
                "model": None
                if d["model_name"] is None
                else {
                    "provider": d["provider"],
                    "name": d["model_name"],
                    "version": d["model_version"],
                },
                "language": d["language"],
                "body": d["body"],
                "status": d["status"],
                "decided_by": d["decided_by"],
                "revision": d["revision"],
            }
            for d in descriptions
        ],
        "relations": {
            "derived_from_id": None if source_hidden else a["derived_from_id"],
            "derivation_kind": None if source_hidden else a["derivation_kind"],
            "derived_ids": [r["id"] for r in derived],
            "replaces_id": None if replaces_hidden else a["replaces_id"],
            "replaced_by_ids": [r["id"] for r in replaced_by],
        },
        "set_ids": list(set_ids),
    }


@router.get("/assets/{id}", operation_id="getAsset", **role("member"))
async def get_asset(
    id: PathId,
    user: User,
    engine: Engine,
    versions: Annotated[Literal["latest", "all"], Query()] = "latest",
) -> dict:
    if versions == "all" and not user.is_admin:
        raise ApiError(403, "forbidden", "versions=all is for the admin")
    async with engine.connect() as conn:
        return await load_asset_detail(conn, id, user, latest=versions == "latest")


# ---- Image bytes

_PREVIEW_PRIORITY = 100  # above everything else, so a person waiting for a preview is served first


def _etag(*parts: object) -> str:
    return '"' + hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:24] + '"'


def _not_modified(request: Request, etag: str) -> bool:
    sent = [t.strip() for t in request.headers.get("if-none-match", "").split(",")]
    return "*" in sent or etag in sent or f"W/{etag}" in sent


def _cache(edit_version: int | None) -> dict[str, str]:
    value = "private, max-age=31536000, immutable" if edit_version is not None else "private, no-cache"
    return {"Cache-Control": value}


async def _present_paths(conn: AsyncConnection, asset_id: int) -> list:
    """The present copies: path, root and the source they are in (path and output folder)."""
    rows = await conn.execute(
        text(
            "SELECT f.relative_path, f.root, s.path AS source_path, s.output_dir FROM asset_files f"
            " JOIN sources s ON s.id = f.source_id WHERE f.asset_id = :id AND f.status = 'present'"
            " ORDER BY f.id LIMIT 20"
        ),
        {"id": asset_id},
    )
    return list(rows)


def _open_first(settings, paths: list):
    """Open the first copy that can be read; None if there is none."""
    from backend.core.sources import open_original

    for loc in paths:
        try:
            return open_original(settings, loc.source_path, loc.output_dir, loc.root, loc.relative_path)
        except (OSError, ValueError):
            continue
    return None


async def _file_chunks(f) -> AsyncIterator[bytes]:
    try:
        while chunk := await asyncio.to_thread(f.read, 256 * 1024):
            yield chunk
    finally:
        f.close()


@router.get("/assets/{id}/image", operation_id="getAssetImage", **role("member"))
async def get_asset_image(
    id: PathId,
    request: Request,
    engine: Engine,
    settings: Config,
    user: User,
    variant: Annotated[Literal["thumb", "preview", "screen", "full", "original"], Query()],
    edit_version: Annotated[int | None, Query(ge=0, le=2_147_483_647)] = None,
) -> Response:
    async with engine.connect() as conn:
        a = (
            await conn.execute(
                text(
                    "SELECT content_hash, mime_type, byte_size, read_error, asset_type,"
                    " coalesce((SELECT max(version) FROM photo_edit_history h"
                    " WHERE h.asset_id = a.id), 0) AS current_version,"
                    f" {hidden_asset('a')} AS hidden FROM assets a WHERE id = :id"
                ),
                {"id": id},
            )
        ).mappings().first()
        if a is None or (a["hidden"] and not user.is_admin):  # hidden photos do not exist for members
            raise ApiError(404, "not_found", "no such photo")
        paths = await _present_paths(conn, id)
    wanted = a["current_version"] if edit_version is None else edit_version
    if wanted > a["current_version"]:
        raise ApiError(404, "not_found", "no such edit version")
    video = a["asset_type"] == "video"
    stand_in = video and variant in ("screen", "full")  # a video has only thumb and preview
    if variant == "screen" and not video:
        raise ApiError(422, "validation_failed", "the screen variant is not available yet")
    if stand_in:
        variant = "preview"
    if variant != "original" and wanted > 0:
        # Edited renderings belong to backend/editor; until it exists they are never ready.
        raise ApiError(404, "preview_not_ready", "this edit version is not rendered yet")
    if variant != "original" and a["read_error"] is not None:
        raise ApiError(404, "image_unreadable", "the image cannot be decoded")
    digest = bytes(a["content_hash"]).hex()
    headers = _cache(edit_version)
    if stand_in:
        headers["X-Image-Variant"] = "preview"

    if variant in ("thumb", "preview"):
        path = preview_path(settings.data_dir, digest, variant)
        try:
            stat = path.stat()
        except FileNotFoundError:
            if not paths:
                raise ApiError(404, "file_missing", "no copy of the file is in the library") from None
            async with engine.begin() as conn:
                await enqueue(conn, "make_previews", f"asset:{id}", id, priority=_PREVIEW_PRIORITY)
            raise ApiError(404, "preview_not_ready", "the previews are being made") from None
        etag = _etag(digest, variant, stat.st_mtime_ns, stat.st_size)
        if _not_modified(request, etag):
            return Response(status_code=304, headers={"ETag": etag, **headers})

        def read() -> bytes:
            return path.read_bytes()

        return Response(
            await asyncio.to_thread(read), media_type="image/webp", headers={"ETag": etag, **headers}
        )

    etag = _etag(digest, variant, wanted)
    if _not_modified(request, etag):
        return Response(status_code=304, headers={"ETag": etag, **headers})
    f = await asyncio.to_thread(_open_first, settings, paths)
    if f is None:
        raise ApiError(404, "file_missing", "no copy of the file is in the library")
    if variant == "original":
        return StreamingResponse(
            _file_chunks(f),
            media_type=a["mime_type"],
            headers={"ETag": etag, "Content-Length": str(a["byte_size"]), **headers},
        )
    try:
        async with _full_slot:
            data = await asyncio.to_thread(
                render_full_jpeg, f, settings.preview_max_pixels, settings.preview_max_pixels_fallback
            )
    except PreviewError as exc:
        status, code = (503, "unavailable") if exc.retry else (404, "file_missing")
        raise ApiError(status, code, "the photo cannot be rendered") from exc
    finally:
        f.close()
    return Response(data, media_type="image/jpeg", headers={"ETag": etag, **headers})


@router.put("/assets/{id}/my-state", operation_id="setMyAssetState", **role("member"))
async def set_my_state(id: PathId, body: MyStateBody, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        exists = (
            await conn.execute(
                text(
                    "SELECT 1 FROM assets a WHERE a.id = :id"
                    + ("" if user.is_admin else f" AND {visible_asset('a')}")
                ),
                {"id": id},
            )
        ).first()
        if exists is None:
            raise ApiError(404, "not_found", "no such photo")
        await conn.execute(
            text(
                "INSERT INTO user_asset_state (user_id, asset_id, rating, is_favourite)"
                " VALUES (:u, :a, :r, :f) ON CONFLICT (user_id, asset_id) DO UPDATE"
                " SET rating = EXCLUDED.rating, is_favourite = EXCLUDED.is_favourite,"
                " updated_at = now()"
            ),
            {"u": user.id, "a": id, "r": body.rating, "f": body.is_favourite},
        )
    return {"rating": body.rating, "is_favourite": body.is_favourite}
