"""Undo of edits by `change_id` (docs/architecture.md, "Undo"), and `bulkSetLocation`.

The database does the work: setting `changes.undone_at` runs trigger `changes_undo` (migration
0010), which puts back each journalled row that is still as the change left it.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.api.common import (
    Body,
    Id,
    PathId,
    begin_change,
    end_change,
    enqueue_for_assets,
)
from backend.api.errors import ApiError
from backend.api.guard import Engine, User, new_router, role
from backend.api.selection import Selection, resolve_selection
from backend.api.sets import _publish_set
from backend.core.events import publish, publish_asset_changes

router = new_router()


async def _journalled_assets(conn: AsyncConnection, change_id: int, kind: str) -> list[int]:
    queries = {
        "asset_tags": "SELECT DISTINCT asset_id FROM asset_tag_changes WHERE change_id = :c",
        "bulk_location": "SELECT DISTINCT asset_id FROM asset_locations WHERE batch_id = :c",
        "video_people": "SELECT DISTINCT asset_id FROM video_person_changes WHERE change_id = :c",
    }
    sql = queries.get(kind)
    if sql is None:
        return []
    rows = await conn.execute(text(sql + " ORDER BY 1 LIMIT 20001"), {"c": change_id})
    return list(rows.scalars())


@router.post("/changes/{id}/undo", operation_id="undoChange", **role("member"))
async def undo_change(id: PathId, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        change = (
            await conn.execute(
                text("SELECT id, user_id, kind, entity_id FROM changes WHERE id = :i FOR UPDATE"),
                {"i": id},
            )
        ).mappings().first()
        if change is None:
            raise ApiError(404, "not_found", "no such change")
        if change["kind"] in ("set_items", "set_delete"):
            # Every set is shared: any member may undo a change to it. A deleted set still counts.
            if (
                await conn.execute(text("SELECT 1 FROM sets WHERE id = :i"), {"i": change["entity_id"]})
            ).first() is None:
                raise ApiError(404, "not_found", "no such change")
        elif change["user_id"] != user.id and not user.is_admin:
            raise ApiError(403, "forbidden", "only the person who made the change, or the admin")
        row = (
            await conn.execute(
                text(
                    "UPDATE changes SET undone_at = now(), undone_by = :u"
                    " WHERE id = :i AND undone_at IS NULL RETURNING undo_matched, undo_changed"
                ),
                {"u": user.id, "i": id},
            )
        ).first()
        if row is None:  # already undone: nothing to do, nothing to send
            return {"matched": 0, "changed": 0, "skipped": 0, "change_id": None}
        kind = change["kind"]
        if kind in ("asset_tags", "bulk_location"):
            ids = await _journalled_assets(conn, id, kind)
            aspects = ["tags"] if kind == "asset_tags" else ["location"]
            await publish_asset_changes(conn, ids, aspects)
            await enqueue_for_assets(conn, "write_xmp", ids, user.id)
            if kind == "bulk_location":
                await enqueue_for_assets(conn, "derive_tags", ids, user.id)
        elif kind == "video_people":
            ids = await _journalled_assets(conn, id, kind)
            await publish_asset_changes(conn, ids, ["people"])
            people = await conn.execute(
                text("SELECT DISTINCT person_id FROM video_person_changes WHERE change_id = :c ORDER BY 1"),
                {"c": id},
            )
            for person_id in people.scalars():
                await publish(conn, "person.changed", {"person_id": person_id, "merged_into_id": None})
        elif kind in ("set_items", "set_delete"):
            live = (
                await conn.execute(
                    text("SELECT 1 FROM sets WHERE id = :i AND deleted_at IS NULL"),
                    {"i": change["entity_id"]},
                )
            ).first()
            if live is not None:
                await _publish_set(
                    conn, change["entity_id"], "items" if kind == "set_items" else "restored"
                )
    return {
        "matched": row.undo_matched,
        "changed": row.undo_changed,
        "skipped": row.undo_matched - row.undo_changed,
        "change_id": None,
    }


# ---------------------------------------------------------------- Bulk location


class PlaceInput(Body):
    type: Literal["place"]
    place_id: Id


class PointInput(Body):
    type: Literal["point"]
    lat: Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
    lon: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]


class UnknownInput(Body):
    type: Literal["unknown"]


LocationInput = Annotated[PlaceInput | PointInput | UnknownInput, Field(discriminator="type")]


class BulkLocationBody(Body):
    selection: Selection
    location: LocationInput
    replace_confirmed: bool = False
    replace_gps: bool = False
    dry_run: bool = False


async def _nearest_place(conn: AsyncConnection, lat: float, lon: float) -> int | None:
    """The closest city or custom place within one degree, from the offline table."""
    return (
        await conn.execute(
            text(
                "SELECT id FROM places WHERE kind IN ('city', 'custom')"
                " AND lat BETWEEN :lat - 1 AND :lat + 1 AND lon BETWEEN :lon - 1 AND :lon + 1"
                " ORDER BY power(lat - :lat, 2) + power((lon - :lon) * cos(radians(:lat)), 2), id LIMIT 1"
            ),
            {"lat": lat, "lon": lon},
        )
    ).scalar_one_or_none()


@router.post("/assets/bulk-location", operation_id="bulkSetLocation", **role("member"))
async def bulk_set_location(body: BulkLocationBody, user: User, engine: Engine) -> dict:
    loc = body.location
    async with engine.connect() as conn:
        ids = await resolve_selection(conn, body.selection, user)
        place_id: int | None = None
        if isinstance(loc, PlaceInput):
            found = await conn.execute(text("SELECT 1 FROM places WHERE id = :i"), {"i": loc.place_id})
            if found.first() is None:
                raise ApiError(404, "not_found", "unknown place")
            place_id = loc.place_id
        elif isinstance(loc, PointInput):
            if loc.lat == 0 and loc.lon == 0:  # cameras write 0,0 when they have no fix
                raise ApiError(422, "validation_failed", "0,0 is not a position")
            place_id = await _nearest_place(conn, loc.lat, loc.lon)
        rows = (
            await conn.execute(
                text(
                    "SELECT a AS id,"
                    " EXISTS (SELECT 1 FROM asset_locations l WHERE l.asset_id = a"
                    "   AND l.status = 'confirmed') AS human,"
                    " EXISTS (SELECT 1 FROM asset_locations l WHERE l.asset_id = a"
                    "   AND l.source IN ('exif_gps', 'video_gps', 'xmp') AND l.status = 'auto') AS gps,"
                    " EXISTS (SELECT 1 FROM asset_locations l WHERE l.asset_id = a"
                    "   AND l.source = 'same_folder_photos' AND l.status = 'auto') AS borrowed"
                    " FROM unnest(CAST(:ids AS bigint[])) AS a"
                ),
                {"ids": ids},
            )
        ).mappings().all()
        unknown = isinstance(loc, UnknownInput)
        targets: list[int] = []
        for r in rows:
            if unknown:  # only a GPS position (or a place borrowed from nearby photos) can be wrong
                ok = (r["gps"] or r["borrowed"]) and not r["human"]
            else:  # a borrowed place is never skipped and never needs `replace_gps`: the new entry wins
                ok = (not r["human"] or body.replace_confirmed) and (not r["gps"] or body.replace_gps)
            if ok:
                targets.append(r["id"])
        result = {
            "matched": len(ids), "changed": len(targets), "skipped": len(ids) - len(targets),
            "change_id": None,
        }
        if body.dry_run or not targets:
            await conn.rollback()
            return result
        change_id = await begin_change(
            conn, user.id, "places.bulk", "asset", None, "bulk_location", {"selected": len(ids)}
        )
        if not unknown:
            await conn.execute(
                text(
                    "INSERT INTO asset_locations (asset_id, source, lat, lon, place_id, status,"
                    " decided_by, decided_at, batch_id)"
                    " SELECT a, 'human', CAST(:lat AS double precision), CAST(:lon AS double precision),"
                    " CAST(:place AS bigint), 'confirmed', :u, clock_timestamp(), :c"
                    " FROM unnest(CAST(:ids AS bigint[])) AS a"
                ),
                {
                    "lat": getattr(loc, "lat", None), "lon": getattr(loc, "lon", None),
                    "place": place_id, "u": user.id, "c": change_id, "ids": targets,
                },
            )
        if unknown or body.replace_gps:
            # `unknown` also rejects a place borrowed from nearby photos, so it is never borrowed
            # again; the undo makes it automatic again (all with this batch_id).
            await conn.execute(
                text(
                    "UPDATE asset_locations SET status = 'rejected', decided_by = :u,"
                    " decided_at = clock_timestamp(), batch_id = :c"
                    " WHERE asset_id = ANY(CAST(:ids AS bigint[]))"
                    " AND (source IN ('exif_gps', 'video_gps', 'xmp')"
                    "      OR (source = 'same_folder_photos' AND CAST(:unknown AS boolean)))"
                    " AND status = 'auto'"
                ),
                {"u": user.id, "c": change_id, "ids": targets, "unknown": unknown},
            )
        await end_change(conn)
        await publish_asset_changes(conn, targets, ["location"])
        await enqueue_for_assets(conn, "write_xmp", targets, user.id)
        await enqueue_for_assets(conn, "derive_tags", targets, user.id)
        await conn.commit()
    result["change_id"] = change_id
    return result
