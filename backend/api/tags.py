"""Tags: list, create, rename, delete, and add or remove them on many photos."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Query, Response
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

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
    enqueue_for_assets,
    fingerprint,
)
from backend.api.errors import ApiError
from backend.api.guard import Engine, User, new_router, role
from backend.api.selection import Selection, resolve_selection
from backend.core.events import publish_asset_changes
from backend.core.visibility import visible_file

router = new_router()

TagKind = Literal["general", "object", "scene", "season", "time_of_day", "event"]
TagName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]

_COUNT = (  # photos hidden as originals are not counted
    "(SELECT count(*) FROM asset_tags x WHERE x.tag_id = t.id AND x.status <> 'rejected'"
    f" AND EXISTS (SELECT 1 FROM asset_files vf WHERE vf.asset_id = x.asset_id AND {visible_file('vf')}))"
)
_TAG_COLUMNS = f"t.id, t.name, t.kind, t.revision, {_COUNT} AS asset_count"


def tag_dict(row) -> dict:
    return {k: row[k] for k in ("id", "name", "kind", "asset_count", "revision")}


# A rename or delete changes how many photos show the tag; clients are told about the first 200.
async def _tag_asset_ids(conn: AsyncConnection, tag_id: int) -> list[int]:
    rows = await conn.execute(
        text(
            "SELECT asset_id FROM asset_tags WHERE tag_id = :t AND status <> 'rejected'"
            " ORDER BY asset_id LIMIT 201"
        ),
        {"t": tag_id},
    )
    return list(rows.scalars())


@router.get("/tags", operation_id="listTags", **role("member"))
async def list_tags(
    user: User,
    engine: Engine,
    q: Annotated[str | None, Query(max_length=100)] = None,
    kind: TagKind | None = None,
    cursor: PageCursor = None,
    limit: PageLimit = 100,
) -> dict:
    q = (q or "").strip() or None
    fp = fingerprint("tags", q, kind)
    after = decode_cursor(cursor, fp, "text")
    where, p = [], {"lim": limit + 1}
    if q is not None:
        where.append(
            "t.search_key LIKE '%' || replace(replace(replace(mm_search_key(CAST(:q AS text)),"
            " '\\', '\\\\'), '%', '\\%'), '_', '\\_') || '%'"
        )
        p["q"] = q
    if kind is not None:
        where.append("t.kind = :kind")
        p["kind"] = kind
    if after is not None:
        where.append('(t.search_key, t.id) > (CAST(:ck AS text) COLLATE "C", :cid)')
        p.update(ck=after[0] if after[0] is not None else "", cid=after[1])
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_TAG_COLUMNS}, t.search_key FROM tags t"
                    f" WHERE {' AND '.join(where) or 'true'} ORDER BY t.search_key, t.id LIMIT :lim"
                ),
                p,
            )
        ).mappings().all()
    page = rows[:limit]
    more = len(rows) > limit
    return {
        "items": [tag_dict(r) for r in page],
        "next_cursor": encode_cursor(fp, page[-1]["search_key"], page[-1]["id"]) if more else None,
    }


class CreateTagBody(Body):
    name: TagName
    kind: TagKind = "general"


@router.post("/tags", operation_id="createTag", **role("member"))
async def create_tag(body: CreateTagBody, response: Response, user: User, engine: Engine) -> dict:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO tags (name, kind, created_by) VALUES (:n, :k, :u)"
                    " ON CONFLICT (search_key) DO NOTHING RETURNING id"
                ),
                {"n": body.name, "k": body.kind, "u": user.id},
            )
        ).first()
        if row is None:  # the name exists in some spelling of its case: return that tag
            tag_id = (
                await conn.execute(
                    text("SELECT id FROM tags WHERE search_key = mm_search_key(:n)"), {"n": body.name}
                )
            ).scalar_one()
        else:
            tag_id = row.id
            response.status_code = 201
            await audit(conn, user.id, "tag.create", "tag", tag_id)
        tag = (
            await conn.execute(
                text(f"SELECT {_TAG_COLUMNS} FROM tags t WHERE t.id = :id"), {"id": tag_id}
            )
        ).mappings().one()
    return tag_dict(tag)


class UpdateTagBody(Body):
    revision: Revision
    name: TagName | None = None
    kind: TagKind | None = None


async def _conflict_or_missing(conn: AsyncConnection, table: str, id: int) -> ApiError:
    """After an UPDATE or DELETE that matched nothing: which error is it? `table` is a constant."""
    current = (
        await conn.execute(text(f"SELECT revision FROM {table} WHERE id = :id"), {"id": id})
    ).scalar_one_or_none()
    if current is None:
        return ApiError(404, "not_found", "not found")
    return ApiError(
        409, "revision_conflict", "it was changed by somebody else", {"current_revision": current}
    )


@router.patch("/tags/{id}", operation_id="updateTag", **role("member"))
async def update_tag(id: PathId, body: UpdateTagBody, user: User, engine: Engine) -> dict:
    changes = {k: getattr(body, k) for k in ("name", "kind") if getattr(body, k) is not None}
    try:
        async with engine.begin() as conn:
            if changes:
                sets = ", ".join(f"{k} = :{k}" for k in changes)  # keys are constants
                row = (
                    await conn.execute(
                        text(
                            f"UPDATE tags t SET {sets} WHERE t.id = :id AND t.revision = :rev"
                            f" RETURNING {_TAG_COLUMNS}"
                        ),
                        {**changes, "id": id, "rev": body.revision},
                    )
                ).mappings().first()
            else:
                row = (
                    await conn.execute(
                        text(f"SELECT {_TAG_COLUMNS} FROM tags t WHERE t.id = :id AND t.revision = :rev"),
                        {"id": id, "rev": body.revision},
                    )
                ).mappings().first()
            if row is None:
                raise await _conflict_or_missing(conn, "tags", id)
            if changes:
                await audit(conn, user.id, "tag.update", "tag", id)
                await publish_asset_changes(conn, await _tag_asset_ids(conn, id), ["tags"])
    except IntegrityError as exc:
        raise ApiError(409, "already_exists", "a tag with that name exists") from exc
    return tag_dict(row)


@router.delete("/tags/{id}", operation_id="deleteTag", status_code=204, **role("admin"))
async def delete_tag(id: PathId, revision: Annotated[int, Query(ge=1, le=2_147_483_647)],
                     user: User, engine: Engine) -> Response:
    async with engine.begin() as conn:
        affected = await _tag_asset_ids(conn, id)
        row = (
            await conn.execute(
                text("DELETE FROM tags WHERE id = :id AND revision = :rev RETURNING id"),
                {"id": id, "rev": revision},
            )
        ).first()
        if row is None:
            raise await _conflict_or_missing(conn, "tags", id)
        await audit(conn, user.id, "tag.delete", "tag", id)
        await publish_asset_changes(conn, affected, ["tags"])
    return Response(status_code=204)


# ---- Many photos at once


class BulkTagsBody(Body):
    selection: Selection
    add_tag_ids: Annotated[list[Id], Field(max_length=50)] = []
    remove_tag_ids: Annotated[list[Id], Field(max_length=50)] = []
    dry_run: bool = False

    @model_validator(mode="after")
    def _valid(self):
        add, remove = set(self.add_tag_ids), set(self.remove_tag_ids)
        if not add and not remove:
            raise ValueError("nothing to add or remove")
        if add & remove:
            raise ValueError("a tag cannot be added and removed together")
        return self


# Adding confirms in the caller's name and also lifts a rejection (a person may change their
# mind). A tag confirmed already is left alone. Removing stores a rejection, even when the photo
# never had the tag, so rules and AI cannot bring it back. `source` of an existing row is kept:
# it says where the tag came from, not who decided.
_SET_TAG = """
INSERT INTO asset_tags (asset_id, tag_id, source, status, decided_by, decided_at)
SELECT a, :t, 'human', :status, :u, clock_timestamp() FROM unnest(CAST(:ids AS bigint[])) AS a
ON CONFLICT (asset_id, tag_id) DO UPDATE
  SET status = EXCLUDED.status, decided_by = EXCLUDED.decided_by, decided_at = EXCLUDED.decided_at
  WHERE asset_tags.status <> EXCLUDED.status
RETURNING asset_id
"""


MAX_PAIRS = 100_000  # photos times tags added and removed


@router.post("/assets/bulk-tags", operation_id="bulkSetTags", **role("member"))
async def bulk_set_tags(body: BulkTagsBody, user: User, engine: Engine) -> dict:
    changed: set[int] = set()
    change_id: int | None = None
    async with engine.connect() as conn:
        ids = await resolve_selection(conn, body.selection, user)
        wanted = list(dict.fromkeys([*body.add_tag_ids, *body.remove_tag_ids]))
        if len(ids) * len(wanted) > MAX_PAIRS:
            raise ApiError(422, "selection_too_large", "more than 100,000 photo-tag pairs")
        known = (
            await conn.execute(
                text("SELECT count(*) FROM tags WHERE id = ANY(CAST(:ids AS bigint[]))"), {"ids": wanted}
            )
        ).scalar_one()
        if known != len(wanted):
            raise ApiError(404, "not_found", "unknown tag")
        change_id = await begin_change(
            conn, user.id, "tags.bulk", "asset", None, "asset_tags", {"selected": len(ids)}
        )
        for tag_id, status in [(t, "confirmed") for t in dict.fromkeys(body.add_tag_ids)] + [
            (t, "rejected") for t in dict.fromkeys(body.remove_tag_ids)
        ]:
            rows = await conn.execute(
                text(_SET_TAG), {"t": tag_id, "status": status, "u": user.id, "ids": ids}
            )
            changed.update(rows.scalars())
        if body.dry_run:
            await conn.rollback()
            change_id = None
        else:
            if changed:
                ordered = sorted(changed)
                await end_change(conn)
                await publish_asset_changes(conn, ordered, ["tags"])
                await enqueue_for_assets(conn, "write_xmp", ordered, user.id)
            else:
                await abandon_change(conn)
                change_id = None
            await conn.commit()
    return {
        "matched": len(ids), "changed": len(changed), "skipped": len(ids) - len(changed),
        "change_id": change_id,
    }
