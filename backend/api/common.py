"""Shared types, cursors and small helpers for the routes."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime
from typing import Annotated, Any

from fastapi import Path, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.api.errors import ApiError
from backend.core.visibility import visible_file

MAX_ID = 9_223_372_036_854_775_807
Id = Annotated[int, Field(ge=1, le=MAX_ID)]
Revision = Annotated[int, Field(ge=1, le=2_147_483_647)]
PathId = Annotated[int, Path(ge=1, le=MAX_ID)]
QueryId = Annotated[int | None, Query(ge=1, le=MAX_ID)]
PageLimit = Annotated[int, Query(ge=1, le=500)]
PageCursor = Annotated[str | None, Query(max_length=2000)]


class Body(BaseModel):
    """Request bodies refuse unknown fields (`additionalProperties: false`)."""

    model_config = ConfigDict(extra="forbid")


# ---- Cursors: opaque, tied to the parameters, validated before use.


def fingerprint(*parts: Any) -> str:
    raw = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def encode_cursor(fp: str, key: Any, last_id: int, direction: str = "f") -> str:
    """`direction` b means "the page before this row"; forward cursors stay as they were."""
    if isinstance(key, datetime):
        key = key.isoformat()
    body: dict = {"f": fp, "k": key, "i": last_id}
    if direction == "b":
        body["d"] = "b"
    raw = json.dumps(body, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None, fp: str, kind: str = "int") -> tuple[Any, int] | None:
    """`kind` is the type of the sort key: int, text, timestamp, timestamptz or none."""
    got = decode_cursor_dir(cursor, fp, kind)
    return None if got is None else (got[0], got[1])


def decode_cursor_dir(
    cursor: str | None, fp: str, kind: str = "int"
) -> tuple[Any, int, str] | None:
    """Like `decode_cursor`, with the direction: "f" (also for cursors made without one) or "b"."""
    if cursor is None:
        return None
    bad = ApiError(422, "invalid_cursor", "the cursor is not valid for these parameters")
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        key, last_id = data["k"], data["i"]
        if data["f"] != fp or isinstance(last_id, bool) or not isinstance(last_id, int):
            raise bad
        if last_id < 0:
            raise bad
        direction = data.get("d", "f")
        if direction not in ("f", "b"):
            raise bad
        if key is not None:
            if kind in ("timestamp", "timestamptz"):
                key = datetime.fromisoformat(key)
            elif kind == "text" and not isinstance(key, str):
                raise bad
            elif kind == "int" and (isinstance(key, bool) or not isinstance(key, int)):
                raise bad
            elif kind == "none":
                raise bad
    except ApiError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeDecodeError) as exc:
        raise bad from exc
    return key, last_id, direction


async def audit(
    conn: AsyncConnection,
    user_id: int,
    action: str,
    entity_type: str,
    entity_id: int | None,
    detail: dict | None = None,
) -> int:
    """One row in the audit log; returns its id. `detail` must not hold passwords, tokens or file names."""
    return (
        await conn.execute(
            text(
                "INSERT INTO audit_log (user_id, action, entity_type, entity_id, detail)"
                " VALUES (:u, :a, :t, :e, CAST(:d AS jsonb)) RETURNING id"
            ),
            {"u": user_id, "a": action, "t": entity_type, "e": entity_id, "d": json.dumps(detail or {})},
        )
    ).scalar_one()


# ---- Undoable edits (docs/architecture.md, "Undo")
#
# One transaction: SAVEPOINT, audit row, start_change(), the changes. The triggers of migration
# 0010 journal every changed asset_tags and set_items row under the change id. If nothing changed,
# `abandon_change` rolls back to the savepoint, so no change and no audit row is left behind.


async def begin_change(
    conn: AsyncConnection,
    user_id: int,
    action: str,
    entity_type: str,
    entity_id: int | None,
    kind: str,
    detail: dict | None = None,
    *,
    change_entity_id: int | None = None,
) -> int:
    await conn.execute(text("SAVEPOINT mm_change"))
    audit_id = await audit(conn, user_id, action, entity_type, entity_id, detail)
    await conn.execute(
        text("SELECT start_change(:a, :k, :e)"), {"a": audit_id, "k": kind, "e": change_entity_id}
    )
    return audit_id


async def end_change(conn: AsyncConnection) -> None:
    await conn.execute(text("RELEASE SAVEPOINT mm_change"))


async def abandon_change(conn: AsyncConnection) -> None:
    """Nothing changed (or a dry run): forget the change, its journal and its audit row."""
    await conn.execute(text("ROLLBACK TO SAVEPOINT mm_change"))
    await conn.execute(text("RELEASE SAVEPOINT mm_change"))


# ---- Hidden originals (docs/openapi.yaml, "Hidden originals")

# A photo is hidden when it has files and none is visible: a file is visible when it is not in an
# `[Originals]` folder and its source is in use (core/visibility.py). `{a}` is the
# alias of the assets table. Use `visible_asset("a")` in every list that is not an admin's check.
def visible_asset(a: str = "a") -> str:
    return (
        f"EXISTS (SELECT 1 FROM asset_files vf WHERE vf.asset_id = {a}.id AND {visible_file('vf')})"
    )


def hidden_asset(a: str = "a") -> str:
    return (
        f"(NOT {visible_asset(a)}"
        f" AND EXISTS (SELECT 1 FROM asset_files hf WHERE hf.asset_id = {a}.id))"
    )


async def enqueue_for_assets(
    conn: AsyncConnection, job_type: str, asset_ids: list[int], user_id: int | None
) -> None:
    """One job per photo (dedupe key `asset:<id>`), in the transaction of the change."""
    if not asset_ids:
        return
    await conn.execute(
        text(
            "SELECT enqueue_job(CAST(:t AS text), 'asset:' || CAST(a AS text), a,"
            " CAST('{}' AS jsonb), NULL, CAST(:u AS bigint))"
            " FROM unnest(CAST(:ids AS bigint[])) AS a"
        ),
        {"t": job_type, "ids": asset_ids, "u": user_id},
    )


async def require_image(conn: AsyncConnection, asset_id: int) -> None:
    """Editing, the AI and similar-photo search are for images only: a video is 409 `not_an_image`
    (docs/architecture.md, "Videos"). Unknown assets are left to the caller's own 404."""
    kind = (
        await conn.execute(text("SELECT asset_type FROM assets WHERE id = :id"), {"id": asset_id})
    ).scalar_one_or_none()
    if kind is not None and kind != "image":
        raise ApiError(409, "not_an_image", "this is a video; this works on photos only")
