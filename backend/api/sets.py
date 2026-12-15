"""Sets (named, ordered groups of photos) and saved views (named filters).

Sets have no visibility: every set is shared, and any member may rename, change and delete any
set and change its photos. Saved views keep a visibility: a private view exists only for its owner
(404 for everybody else, the admin included); a shared one is visible to everybody, but only its
owner or the admin may change or delete it (403).
"""

from __future__ import annotations

import json
from typing import Annotated, Literal

from fastapi import Query
from pydantic import StringConstraints, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.api.common import (
    Body,
    Id,
    PathId,
    Revision,
    abandon_change,
    audit,
    begin_change,
    end_change,
)
from backend.api.errors import ApiError
from backend.api.filters import AssetFilter
from backend.api.guard import CurrentUser, Engine, User, new_router, role
from backend.api.selection import Selection, resolve_selection
from backend.core.events import publish
from backend.core.serialize import iso

router = new_router()

Visibility = Literal["private", "shared"]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
RevisionParam = Annotated[int, Query(ge=1, le=2_147_483_647)]

_SET_COLUMNS = (
    "s.id, s.owner_id, s.name, s.description, s.cover_asset_id, s.updated_at,"
    " s.revision, (SELECT count(*) FROM set_items i WHERE i.set_id = s.id) AS asset_count"
)
# A deleted set or view (kept 30 days for undo) does not exist for anybody.
_VISIBLE = "(s.deleted_at IS NULL AND (s.visibility = 'shared' OR s.owner_id = :me))"  # saved views
_SET_LIVE = "s.deleted_at IS NULL"


def set_dict(row) -> dict:
    out = {k: row[k] for k in ("id", "owner_id", "name", "description",
                               "cover_asset_id", "asset_count", "revision")}
    out["updated_at"] = iso(row["updated_at"])
    return out


async def _publish_set(conn: AsyncConnection, set_id: int, change: str) -> None:
    """Every set is shared: the event goes to everybody."""
    await publish(conn, "set.changed", {"set_id": set_id, "change": change})


async def _locked_visible(
    conn: AsyncConnection, table: str, id: int, user: CurrentUser, *, manage: bool
):
    """The row, locked. 404 if the user cannot see it; with `manage`, 403 unless owner or admin.
    `table` is a constant ("saved_views")."""
    row = (
        await conn.execute(
            text(
                f"SELECT * FROM {table} s WHERE s.id = :id AND {_VISIBLE} FOR NO KEY UPDATE"
            ),
            {"id": id, "me": user.id},
        )
    ).mappings().first()
    if row is None:
        raise ApiError(404, "not_found", "not found")
    if manage and row["owner_id"] != user.id and not user.is_admin:
        raise ApiError(403, "forbidden", "only the owner or the admin may do this")
    return row


async def _locked_set(conn: AsyncConnection, id: int):
    """A live set, locked. 404 if it does not exist or was deleted; any member may change it."""
    row = (
        await conn.execute(
            text("SELECT * FROM sets s WHERE s.id = :id AND s.deleted_at IS NULL FOR NO KEY UPDATE"),
            {"id": id},
        )
    ).mappings().first()
    if row is None:
        raise ApiError(404, "not_found", "not found")
    return row


def _check_revision(row, revision: int) -> None:
    if row["revision"] != revision:
        raise ApiError(
            409, "revision_conflict", "it was changed by somebody else",
            {"current_revision": row["revision"]},
        )


async def _load_set(conn: AsyncConnection, set_id: int) -> dict:
    row = (
        await conn.execute(text(f"SELECT {_SET_COLUMNS} FROM sets s WHERE s.id = :id"), {"id": set_id})
    ).mappings().one()
    return set_dict(row)


# ---------------------------------------------------------------- Sets


@router.get("/sets", operation_id="listSets", **role("member"))
async def list_sets(user: User, engine: Engine) -> dict:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                f"SELECT {_SET_COLUMNS} FROM sets s WHERE {_SET_LIVE}"
                " ORDER BY lower(s.name), s.id LIMIT 5000"
            ),
        )
        return {"items": [set_dict(r) for r in rows.mappings()]}


class CreateSetBody(Body):
    name: Name
    description: Annotated[str, StringConstraints(max_length=2000)] = ""


@router.post("/sets", operation_id="createSet", status_code=201, **role("member"))
async def create_set(body: CreateSetBody, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        set_id = (
            await conn.execute(
                text(
                    "INSERT INTO sets (owner_id, name, description)"
                    " VALUES (:u, :n, :d) RETURNING id"
                ),
                {"u": user.id, "n": body.name, "d": body.description},
            )
        ).scalar_one()
        await audit(conn, user.id, "set.create", "set", set_id)
        await _publish_set(conn, set_id, "details")
        return await _load_set(conn, set_id)


@router.get("/sets/{id}", operation_id="getSet", **role("member"))
async def get_set(id: PathId, user: User, engine: Engine) -> dict:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(f"SELECT {_SET_COLUMNS} FROM sets s WHERE s.id = :id AND {_SET_LIVE}"),
                {"id": id},
            )
        ).mappings().first()
    if row is None:
        raise ApiError(404, "not_found", "no such set")
    return set_dict(row)


class UpdateSetBody(Body):
    revision: Revision
    name: Name | None = None
    description: Annotated[str, StringConstraints(max_length=2000)] | None = None
    cover_asset_id: Id | None = None  # may be sent as null to clear it

    @model_validator(mode="after")
    def _no_nulls(self):
        for field in ("name", "description"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(field)
        return self


@router.patch("/sets/{id}", operation_id="updateSet", **role("member"))
async def update_set(id: PathId, body: UpdateSetBody, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        row = await _locked_set(conn, id)
        _check_revision(row, body.revision)
        changes = {
            k: getattr(body, k)
            for k in ("name", "description", "cover_asset_id")
            if k in body.model_fields_set
        }
        cover = changes.get("cover_asset_id")
        if cover is not None:
            in_set = (
                await conn.execute(
                    text("SELECT 1 FROM set_items WHERE set_id = :s AND asset_id = :a"),
                    {"s": id, "a": cover},
                )
            ).first()
            if in_set is None:
                raise ApiError(422, "validation_failed", "the cover must be a photo in the set")
        if changes:
            sets = ", ".join(f"{k} = :{k}" for k in changes)  # keys are constants
            await conn.execute(text(f"UPDATE sets SET {sets} WHERE id = :id"), {**changes, "id": id})
            await audit(conn, user.id, "set.update", "set", id)
            await _publish_set(conn, id, "details")
        return await _load_set(conn, id)


@router.delete("/sets/{id}", operation_id="deleteSet", **role("member"))
async def delete_set(id: PathId, revision: RevisionParam, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        row = await _locked_set(conn, id)
        _check_revision(row, revision)
        change_id = await begin_change(
            conn, user.id, "set.delete", "set", id, "set_delete", change_entity_id=id
        )
        await conn.execute(
            text("UPDATE sets SET deleted_at = now(), deleted_by = :u WHERE id = :id"),
            {"u": user.id, "id": id},
        )
        await end_change(conn)
        await _publish_set(conn, id, "deleted")
    return {"change_id": change_id}


class SetItemsBody(Body):
    action: Literal["add", "remove", "move"]
    selection: Selection
    before_asset_id: Id | None = None

    @model_validator(mode="after")
    def _valid(self):
        if self.action == "move" and self.selection.asset_ids is None:
            raise ValueError("move needs asset_ids")
        if self.action != "move" and "before_asset_id" in self.model_fields_set:
            raise ValueError("before_asset_id is only for move")
        return self


@router.post("/sets/{id}/items", operation_id="changeSetItems", **role("member"))
async def change_set_items(id: PathId, body: SetItemsBody, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        await _locked_set(conn, id)
        ids = await resolve_selection(conn, body.selection, user)
        p = {"s": id, "ids": ids, "u": user.id}
        change_id = await begin_change(
            conn, user.id, f"set.items.{body.action}", "set", id, "set_items",
            {"selected": len(ids)}, change_entity_id=id,
        )
        if body.action == "add":
            changed = await _add_items(conn, p)
        elif body.action == "remove":
            changed = await _remove_items(conn, p)
        else:
            changed = await _move_items(conn, p, body.before_asset_id)
        if changed:
            await end_change(conn)
            await _publish_set(conn, id, "items")
        else:
            await abandon_change(conn)
            change_id = None
    return {"matched": len(ids), "changed": changed, "skipped": len(ids) - changed, "change_id": change_id}


async def _add_items(conn: AsyncConnection, p: dict) -> int:
    base = (
        await conn.execute(
            text("SELECT coalesce(max(position), 0) FROM set_items WHERE set_id = :s"), {"s": p["s"]}
        )
    ).scalar_one()
    rows = await conn.execute(
        text(
            "INSERT INTO set_items (set_id, asset_id, position, added_by)"
            " SELECT :s, a, :base + n, :u"
            " FROM unnest(CAST(:ids AS bigint[])) WITH ORDINALITY AS t(a, n)"
            " ON CONFLICT (set_id, asset_id) DO NOTHING RETURNING asset_id"
        ),
        {**p, "base": base},
    )
    return len(rows.all())


async def _remove_items(conn: AsyncConnection, p: dict) -> int:
    rows = await conn.execute(
        text(
            "DELETE FROM set_items WHERE set_id = :s AND asset_id = ANY(CAST(:ids AS bigint[]))"
            " RETURNING asset_id"
        ),
        {"s": p["s"], "ids": p["ids"]},
    )
    removed = list(rows.scalars())
    if removed:  # a cover that left the set is cleared
        await conn.execute(
            text(
                "UPDATE sets SET cover_asset_id = NULL"
                " WHERE id = :s AND cover_asset_id = ANY(CAST(:r AS bigint[]))"
            ),
            {"s": p["s"], "r": removed},
        )
    return len(removed)


async def _move_items(conn: AsyncConnection, p: dict, before: int | None) -> int:
    order = list(
        (
            await conn.execute(
                text("SELECT asset_id FROM set_items WHERE set_id = :s ORDER BY position, asset_id"),
                {"s": p["s"]},
            )
        ).scalars()
    )
    present = set(order)
    moving = [a for a in p["ids"] if a in present]
    if before is not None and (before not in present or before in moving):
        raise ApiError(422, "validation_failed", "before_asset_id must be in the set and not moved")
    if not moving:
        return 0
    moved = set(moving)
    rest = [a for a in order if a not in moved]
    at = len(rest) if before is None else rest.index(before)
    new_order = rest[:at] + moving + rest[at:]
    await conn.execute(
        text(
            "UPDATE set_items i SET position = v.pos"
            " FROM unnest(CAST(:a AS bigint[]), CAST(:pos AS integer[])) AS v(asset, pos)"
            " WHERE i.set_id = :s AND i.asset_id = v.asset AND i.position <> v.pos"
        ),
        {"s": p["s"], "a": new_order, "pos": list(range(1, len(new_order) + 1))},
    )
    return len(moving)


# ---------------------------------------------------------------- Saved views

_SortSaved = Literal["taken_desc", "taken_asc", "added_desc", "name_asc"]  # not set_order
_VIEW_COLUMNS = "s.id, s.owner_id, s.name, s.visibility, s.filter, s.sort, s.revision"


def view_dict(row) -> dict:
    return {k: row[k] for k in ("id", "owner_id", "name", "visibility", "filter", "sort", "revision")}


def _filter_json(f: AssetFilter) -> str:
    if f.versions != "latest":  # only the admin may ask for it, and a view cannot keep it
        raise ApiError(422, "validation_failed", "a saved view cannot use versions: all")
    if f.face_cluster_id is not None:  # groups are replaced by regrouping
        raise ApiError(422, "validation_failed", "a saved view cannot use face_cluster_id")
    return json.dumps(f.model_dump(mode="json", exclude_unset=True, exclude_none=True))


@router.get("/saved-views", operation_id="listSavedViews", **role("member"))
async def list_saved_views(user: User, engine: Engine) -> dict:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                f"SELECT {_VIEW_COLUMNS} FROM saved_views s WHERE {_VISIBLE}"
                " ORDER BY lower(s.name), s.id LIMIT 5000"
            ),
            {"me": user.id},
        )
        return {"items": [view_dict(r) for r in rows.mappings()]}


class CreateViewBody(Body):
    name: Name
    visibility: Visibility = "private"
    filter: AssetFilter
    sort: _SortSaved = "taken_desc"


@router.post("/saved-views", operation_id="createSavedView", status_code=201, **role("member"))
async def create_saved_view(body: CreateViewBody, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO saved_views AS s (owner_id, name, visibility, filter, sort)"
                    " VALUES (:u, :n, :v, CAST(:f AS jsonb), :o)"
                    f" RETURNING {_VIEW_COLUMNS}"
                ),
                {"u": user.id, "n": body.name, "v": body.visibility,
                 "f": _filter_json(body.filter), "o": body.sort},
            )
        ).mappings().one()
        await audit(conn, user.id, "view.create", "saved_view", row["id"])
    return view_dict(row)


class UpdateViewBody(Body):
    revision: Revision
    name: Name | None = None
    visibility: Visibility | None = None
    filter: AssetFilter | None = None
    sort: _SortSaved | None = None

    @model_validator(mode="after")
    def _no_nulls(self):
        for field in ("name", "visibility", "filter", "sort"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(field)
        return self


@router.patch("/saved-views/{id}", operation_id="updateSavedView", **role("member"))
async def update_saved_view(id: PathId, body: UpdateViewBody, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        row = await _locked_visible(conn, "saved_views", id, user, manage=True)
        _check_revision(row, body.revision)
        changes: dict = {
            k: getattr(body, k) for k in ("name", "visibility", "sort") if k in body.model_fields_set
        }
        sets = [f"{k} = :{k}" for k in changes]  # keys are constants
        if "filter" in body.model_fields_set:
            changes["filter"] = _filter_json(body.filter)  # type: ignore[arg-type]
            sets.append("filter = CAST(:filter AS jsonb)")
        if sets:
            await conn.execute(
                text(f"UPDATE saved_views SET {', '.join(sets)} WHERE id = :id"), {**changes, "id": id}
            )
            await audit(conn, user.id, "view.update", "saved_view", id)
        out = (
            await conn.execute(
                text(f"SELECT {_VIEW_COLUMNS} FROM saved_views s WHERE s.id = :id"), {"id": id}
            )
        ).mappings().one()
    return view_dict(out)


@router.delete("/saved-views/{id}", operation_id="deleteSavedView", **role("member"))
async def delete_saved_view(id: PathId, revision: RevisionParam, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        row = await _locked_visible(conn, "saved_views", id, user, manage=True)
        _check_revision(row, revision)
        change_id = await begin_change(
            conn, user.id, "view.delete", "saved_view", id, "saved_view_delete", change_entity_id=id
        )
        await conn.execute(
            text("UPDATE saved_views SET deleted_at = now(), deleted_by = :u WHERE id = :id"),
            {"u": user.id, "id": id},
        )
        await end_change(conn)
    return {"change_id": change_id}
