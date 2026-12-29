"""`AssetSelection` from docs/openapi.yaml: photos by ID, or every photo that matches a filter."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.api.common import Body, Id, visible_asset
from backend.api.errors import ApiError
from backend.api.filters import SUMMARY_JOIN, AssetFilter, build_where
from backend.api.guard import CurrentUser

MAX_SELECTION = 20_000
_MODIFIERS = frozenset({"include_subfolders", "include_suggested_people", "include_probable_videos", "versions"})


def has_condition(f: AssetFilter) -> bool:
    for name in AssetFilter.model_fields:
        if name in _MODIFIERS:
            continue
        value = getattr(f, name)
        if value is None or value is False or value == [] or (name == "media_kind" and value == "all"):
            continue
        return True
    return False


class Selection(Body):
    asset_ids: Annotated[list[Id], Field(min_length=1, max_length=1000)] | None = None
    filter: AssetFilter | None = None

    @model_validator(mode="after")
    def _one_of(self):
        if (self.asset_ids is None) == (self.filter is None):
            raise ValueError("give asset_ids or filter")
        if self.filter is not None and not has_condition(self.filter):
            raise ValueError("the filter needs at least one condition")
        return self


async def resolve_selection(conn: AsyncConnection, sel: Selection, user: CurrentUser) -> list[int]:
    """Photo IDs, without repeats. IDs the client named must all exist (404); a filter may match
    at most 20,000 photos (422 `selection_too_large`). A hidden photo is unknown to members."""
    if sel.asset_ids is not None:
        ids = list(dict.fromkeys(sel.asset_ids))
        only_visible = "" if user.is_admin else f" AND {visible_asset('assets')}"
        found = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM assets WHERE id = ANY(CAST(:ids AS bigint[]))" + only_visible
                ),
                {"ids": ids},
            )
        ).scalar_one()
        if found != len(ids):
            raise ApiError(404, "not_found", "unknown photo")
        return ids
    assert sel.filter is not None
    where, p = await build_where(conn, sel.filter, user, lock_cluster=True)
    p["lim"] = MAX_SELECTION + 1
    rows = await conn.execute(
        text(
            f"SELECT a.id FROM assets a {SUMMARY_JOIN} WHERE {' AND '.join(where) or 'true'}"
            " ORDER BY a.taken_at ASC NULLS LAST, a.id LIMIT :lim"
        ),
        p,
    )
    ids = list(rows.scalars())
    if len(ids) > MAX_SELECTION:
        raise ApiError(422, "selection_too_large", "the selection has more than 20,000 photos")
    return ids
