"""Source folders: listSources, createSource, updateSource, deleteSource and browseServerFolders
(docs/architecture.md, "Sources"). All admin only: they choose what the server reads."""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated

from fastapi import Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.api.common import Body, PathId, Revision, audit
from backend.api.errors import ApiError
from backend.api.guard import Config, Engine, User, new_router, role
from backend.core import sources as src
from backend.core.db import sqlstate
from backend.core.events import publish
from backend.core.scans import queue_source_scan, scan_pending
from backend.core.serialize import iso

log = logging.getLogger(__name__)
router = new_router()

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
ServerPath = Annotated[str, Field(min_length=2, max_length=1000)]
Scope = Annotated[str, Field(pattern="^(everything|year_folders)$")]
FirstYear = Annotated[int, Field(ge=1800, le=2999)]
DEFAULT_FIRST_YEAR = 1997

_SELECT = (
    "SELECT s.id, s.name, s.path, s.path_key, s.scope, s.first_year, s.created_at, s.removed_at,"
    " s.revision, s.output_dir,"
    " (SELECT f.id FROM folders f WHERE f.source_id = s.id AND f.parent_id IS NULL) AS root_folder_id,"
    " (SELECT max(r.finished_at) FROM scan_runs r WHERE r.source_id = s.id AND r.folder_id IS NULL"
    "  AND r.status = 'completed') AS last_full_scan_at FROM sources s"
)


def _source_dict(row, request: Request) -> dict:
    from backend.sync.watcher import is_local_disk  # the watcher's own rule: only local disks

    status = request.app.state.status
    removed = row["removed_at"] is not None
    return {
        "id": row["id"],
        "name": row["name"],
        "path": row["path"],
        "scope": row["scope"],
        "first_year": row["first_year"],
        "root_folder_id": row["root_folder_id"],
        "available": (not removed) and status.is_available(row["id"]),
        "watched": (not removed)
        and is_local_disk(row["path"] or "")
        and request.app.state.settings.watch_enabled,
        "last_full_scan_at": iso(row["last_full_scan_at"]),
        "created_at": iso(row["created_at"]),
        "removed_at": iso(row["removed_at"]),
        "revision": row["revision"],
    }


async def _load(conn, source_id: int):
    return (await conn.execute(text(_SELECT + " WHERE s.id = :i"), {"i": source_id})).mappings().first()


_SCAN_OR_OPERATION = "a scan of this source runs or a file operation is pending"


def _path_error(exc: src.SourcePathError) -> ApiError:
    if exc.kind == "invalid":
        fields = [{"field": "path", "problem": "invalid_path"}]
        return ApiError(422, "validation_failed", exc.message, {"fields": fields})
    return ApiError(409, "path_unavailable", exc.message, {"reason": exc.reason})


async def _canonical(raw: str) -> src.Canonical:
    try:
        return await src.run_limited(src.canonicalise, raw)
    except src.SourcePathError as exc:
        raise _path_error(exc) from None


def _default_name(path: str) -> str:
    """The last part of the path; the share name for a share root; `D:` for a drive root."""
    p = path.rstrip("\\/")
    if len(p) == 2 and p[1] == ":":
        return p
    name = p.replace("\\", "/").rsplit("/", 1)[-1]
    return (name or p).strip()[:100] or "Source"


def _db_error(exc: DBAPIError, *, removing: bool = False) -> ApiError | None:
    state = sqlstate(exc)
    if state == "23P01":
        return ApiError(409, "source_overlap", "this folder overlaps another source")
    if state == "55006":
        if removing:
            return ApiError(409, "already_running", _SCAN_OR_OPERATION)
        return ApiError(409, "conflict", _SCAN_OR_OPERATION)
    if state == "23505":
        text_ = str(exc.orig)
        if "name" in text_:
            return ApiError(409, "already_exists", "a source with this name exists", {"field": "name"})
        return ApiError(409, "already_exists", "a source with this folder exists")
    return None


async def _pending_operation(conn, source_id: int) -> None:
    """409 `conflict` while a file operation of the source is pending (the database refuses it too)."""
    pending = (
        await conn.execute(
            text("SELECT 1 FROM fs_operations WHERE source_id = :s AND status = 'pending' LIMIT 1"),
            {"s": source_id},
        )
    ).first()
    if pending:
        raise ApiError(409, "conflict", "a file operation of this source is pending")


async def _others(conn, *, exclude: int | None = None) -> list:
    rows = await conn.execute(
        text("SELECT id, path, path_key, removed_at FROM sources WHERE path_key IS NOT NULL"
             " AND (CAST(:x AS bigint) IS NULL OR id <> :x) ORDER BY id"),
        {"x": exclude},
    )
    return list(rows.mappings())


async def _check_folder(settings, conn, canon: src.Canonical, *, exclude: int | None = None) -> dict | None:
    """Folder rules of "Comparing source paths" (steps 5 to 7). Raises 409 `already_exists` or
    `source_overlap`; returns the removed source with the same folder, if there is one."""
    rows = await _others(conn, exclude=exclude)
    in_use = [r for r in rows if r["removed_at"] is None]
    for r in in_use:
        if r["path_key"] == canon.key:
            raise ApiError(409, "already_exists", "this folder is already a source", {"source_id": r["id"]})
    for r in in_use:
        if src.contains(r["path_key"], canon.key) or src.contains(canon.key, r["path_key"]):
            raise ApiError(
                409, "source_overlap", "this folder overlaps another source", {"source_id": r["id"]}
            )
    if src.is_reserved(canon.key, settings):
        raise ApiError(409, "source_overlap", "this folder holds the server's own files", {"reserved": True})
    try:  # names a string cannot match
        same = await src.run_limited(
            src.same_place, canon.path, [(r["id"], r["path"]) for r in in_use if r["path"]]
        )
    except src.SourcePathError:
        same = None
    if same is not None:
        kind, sid = same
        if kind == "equal":
            raise ApiError(409, "already_exists", "this folder is already a source", {"source_id": sid})
        raise ApiError(409, "source_overlap", "this folder overlaps another source", {"source_id": sid})
    return next((r for r in rows if r["removed_at"] is not None and r["path_key"] == canon.key), None)


async def _check_name(conn, name: str, *, exclude: int | None = None) -> None:
    taken = (
        await conn.execute(
            text(
                "SELECT 1 FROM sources WHERE removed_at IS NULL"
                " AND mm_path_key(name) = mm_path_key(CAST(:n AS text))"
                " AND (CAST(:x AS bigint) IS NULL OR id <> :x)"
            ),
            {"n": name, "x": exclude},
        )
    ).first()
    if taken:
        raise ApiError(409, "already_exists", "a source with this name exists", {"field": "name"})


@router.get("/sources", operation_id="listSources", **role("admin"))
async def list_sources(user: User, engine: Engine, request: Request) -> dict:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(text(_SELECT + " ORDER BY (s.removed_at IS NOT NULL), s.id"))
        ).mappings().all()
    return {"items": [_source_dict(r, request) for r in rows]}


class CreateSourceBody(Body):
    path: ServerPath
    name: Name | None = None
    scope: Scope | None = None
    first_year: FirstYear | None = None

    @model_validator(mode="after")
    def _year(self):
        if self.first_year is not None and self.scope != "year_folders":
            raise ValueError("first_year goes with scope year_folders")
        return self


@router.post("/sources", operation_id="createSource", **role("admin"))
async def create_source(
    body: CreateSourceBody, user: User, engine: Engine, settings: Config, request: Request
):
    canon = await _canonical(body.path)
    restored = False
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('mm_sources', 0))"))
        old = await _check_folder(settings, conn, canon)
        try:
            if old is not None:  # the folder of a removed source: it comes back with everything
                restored = True
                sid = old["id"]
                sets = ["removed_at = NULL", "removed_by = NULL", "path = :path"]
                p = {"i": sid, "path": canon.path}
                if body.name is not None:
                    await _check_name(conn, body.name, exclude=sid)
                    sets.append("name = :name")
                    p["name"] = body.name
                else:
                    await _check_name(conn, (await _load(conn, sid))["name"], exclude=sid)
                if body.scope is not None:
                    if await scan_pending(conn, sid):  # as updateSource: the scope does not change under a scan
                        raise ApiError(409, "already_running", "a scan of this source runs or is queued")
                    sets +=["scope = :scope", "first_year = :fy"]
                    p["scope"] = body.scope
                    year_folders = body.scope == "year_folders"
                    p["fy"] = (body.first_year or DEFAULT_FIRST_YEAR) if year_folders else None
                await conn.execute(text(f"UPDATE sources SET {', '.join(sets)} WHERE id = :i"), p)
            else:
                name = body.name or _default_name(canon.path)
                await _check_name(conn, name)
                scope = body.scope or "everything"
                first_year = (body.first_year or DEFAULT_FIRST_YEAR) if scope == "year_folders" else None
                sid = (
                    await conn.execute(
                        text(
                            "INSERT INTO sources (name, path, path_key, scope, first_year, created_by)"
                            " VALUES (:n, :p, :k, :s, :y, :u) RETURNING id"
                        ),
                        {
                            "n": name, "p": canon.path, "k": canon.key, "s": scope,
                            "y": first_year, "u": user.id,
                        },
                    )
                ).scalar_one()
        except DBAPIError as exc:
            mapped = _db_error(exc)
            if mapped is None:
                raise
            raise mapped from None
        job_id = await queue_source_scan(conn, sid, user.id)
        await audit(conn, user.id, "source.restore" if restored else "source.add", "source", sid)
        change = "restored" if restored else "added"
        await publish(conn, "source.changed", {"source_id": sid, "change": change})
        if restored:
            await publish(conn, "resync", {"reason": "source"})
        row = await _load(conn, sid)
    request.app.state.status.invalidate(sid)
    await request.app.state.status.refresh(only_new=True)
    _refresh_watcher(request)
    if restored:
        _requeue_in_background(request.app, engine)
    out = {**_source_dict(row, request), "restored": restored, "job_id": job_id}
    return JSONResponse(out, status_code=200 if restored else 201)


def _refresh_watcher(request: Request) -> None:
    """A source was added, changed or removed: the watcher looks at the sources again."""
    watcher = getattr(request.app.state, "watcher", None)
    if watcher is not None:
        watcher.refresh()


def _requeue_in_background(app, engine) -> None:
    """A source came back: queue only what its photos are missing (the rule of `requeue`)."""
    from backend.core.requeue import requeue_missing

    async def run() -> None:
        try:
            await requeue_missing(
                engine, videos=app.state.status.video_tools_available,
                video_faces=app.state.settings.video_faces == "on",
            )
        except Exception as exc:
            log.warning("requeue after restoring a source failed (%s)", type(exc).__name__)

    tasks = getattr(app.state, "background", None)
    if tasks is None:
        tasks = app.state.background = set()
    task = asyncio.create_task(run())
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def _bad_year(problem: str) -> ApiError:
    return ApiError(422, "validation_failed", "first_year goes with scope year_folders",
                    {"fields": [{"field": "first_year", "problem": problem}]})


async def _scope_counts(conn, source_id: int, scope: str, first_year: int | None) -> dict[str, int]:
    """`source_scope_preview` (0021): what the new scope would hide and show again."""
    row = (
        await conn.execute(
            text("SELECT * FROM source_scope_preview(:s, :sc, :fy)"),
            {"s": source_id, "sc": scope, "fy": first_year},
        )
    ).mappings().one()
    return {k: int(row[k]) for k in ("hide_images", "hide_videos", "show_images", "show_videos")}


def _widens(old_scope: str, old_year: int | None, scope: str, year: int | None) -> bool:
    """A wider scope reads folders not read before: everything from year_folders, or an earlier year."""
    if old_scope == "year_folders" and scope == "everything":
        return True
    return old_scope == "year_folders" and scope == "year_folders" and (year or 0) < (old_year or 0)


@router.get("/sources/{id}/scope-preview", operation_id="previewSourceScope", **role("admin"))
async def preview_source_scope(
    id: PathId, user: User, engine: Engine,
    scope: Scope, first_year: Annotated[int | None, Query(ge=1800, le=2999)] = None,
) -> dict:
    if scope == "year_folders" and first_year is None:
        raise _bad_year("required")
    if scope == "everything" and first_year is not None:
        raise _bad_year("not_allowed")
    async with engine.connect() as conn:
        cur = await _load(conn, id)
        if cur is None or cur["removed_at"] is not None:
            raise ApiError(404, "not_found", "no such source")
        counts = await _scope_counts(conn, id, scope, first_year)
    return {"source_id": id, "scope": scope, "first_year": first_year, "revision": cur["revision"],
            **counts}


class UpdateSourceBody(Body):
    revision: Revision
    name: Name | None = None
    path: ServerPath | None = None
    scope: Scope | None = None
    first_year: FirstYear | None = None

    @model_validator(mode="after")
    def _some(self):
        if len(self.model_fields_set) < 2:
            raise ValueError("nothing to change")
        return self


@router.patch("/sources/{id}", operation_id="updateSource", **role("admin"))
async def update_source(
    id: PathId, body: UpdateSourceBody, user: User, engine: Engine, settings: Config, request: Request
) -> dict:
    canon = await _canonical(body.path) if body.path is not None else None
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('mm_sources', 0))"))
        cur = (
            await conn.execute(text(_SELECT + " WHERE s.id = :i FOR UPDATE OF s"), {"i": id})
        ).mappings().first()
        if cur is None or cur["removed_at"] is not None:
            raise ApiError(404, "not_found", "no such source")
        if cur["revision"] != body.revision:
            raise ApiError(409, "revision_conflict", "it was changed by somebody else",
                           {"current_revision": cur["revision"]})
        sets: dict = {}
        fields = body.model_fields_set
        if "name" in fields and body.name is not None and body.name != cur["name"]:
            await _check_name(conn, body.name, exclude=id)
            sets["name"] = body.name
        path_changed = canon is not None and canon.key != cur["path_key"]
        if canon is not None and (path_changed or canon.path != cur["path"]):
            if path_changed:
                old = await _check_folder(settings, conn, canon, exclude=id)
                if old is not None:
                    raise ApiError(409, "already_exists", "a removed source holds this folder; add it again",
                                   {"source_id": old["id"]})
            sets["path"], sets["path_key"] = canon.path, canon.key
        scope = body.scope if "scope" in fields and body.scope is not None else cur["scope"]
        if body.first_year is not None and scope != "year_folders":
            raise ApiError(422, "validation_failed", "first_year goes with scope year_folders",
                           {"fields": [{"field": "first_year", "problem": "not_allowed"}]})
        first_year = (
            (body.first_year if body.first_year is not None else (cur["first_year"] or DEFAULT_FIRST_YEAR))
            if scope == "year_folders" else None
        )
        scope_changed = scope != cur["scope"] or first_year != cur["first_year"]
        if scope_changed:
            sets.update(scope=scope, first_year=first_year)
        rescan = path_changed or (
            scope_changed and _widens(cur["scope"], cur["first_year"], scope, first_year)
        )
        if (path_changed or scope_changed) and await scan_pending(conn, id):
            raise ApiError(409, "already_running", "a scan of this source runs or is queued")
        if path_changed or scope_changed:
            await _pending_operation(conn, id)
        job_id = None
        counts: dict[str, int] | None = None
        if sets:
            if scope_changed:  # before the UPDATE, in this transaction: exactly what it will do
                counts = await _scope_counts(conn, id, scope, first_year)
            try:
                assigns = ", ".join(f"{k} = :{k}" for k in sets)  # keys are constants above
                await conn.execute(text(f"UPDATE sources SET {assigns}, updated_at = now() WHERE id = :i"),
                                   {**sets, "i": id})
            except DBAPIError as exc:
                mapped = _db_error(exc)
                if mapped is None:
                    raise
                raise mapped from None  # a scan running now was refused above (already_running)
            if rescan:
                job_id = await queue_source_scan(conn, id, user.id)
            detail: dict = {"fields": sorted(sets)}
            if counts is not None:
                detail.update(counts)
            await audit(conn, user.id, "source.update", "source", id, detail)
            await publish(conn, "source.changed", {"source_id": id, "change": "updated"})
            if counts is not None and any(counts.values()):
                await publish(conn, "resync", {"reason": "source"})
        row = await _load(conn, id)
    if sets:
        _refresh_watcher(request)
    if counts is not None and (counts["show_images"] or counts["show_videos"]):
        _requeue_in_background(request.app, engine)  # only what the returning photos miss
    if "path" in sets:
        request.app.state.status.invalidate(id)
        await request.app.state.status.refresh(only_new=True)
    return {**_source_dict(row, request), "restored": False, "job_id": job_id}


@router.delete("/sources/{id}", operation_id="deleteSource", **role("admin"))
async def delete_source(
    id: PathId, revision: Annotated[int, Query(ge=1, le=2_147_483_647)], user: User, engine: Engine,
    request: Request,
) -> dict:
    async with engine.begin() as conn:
        await conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('mm_sources', 0))"))
        cur = (
            await conn.execute(text(_SELECT + " WHERE s.id = :i FOR UPDATE OF s"), {"i": id})
        ).mappings().first()
        if cur is None or cur["removed_at"] is not None:
            raise ApiError(404, "not_found", "no such source")
        if cur["revision"] != revision:
            raise ApiError(409, "revision_conflict", "it was changed by somebody else",
                           {"current_revision": cur["revision"]})
        if await scan_pending(conn, id):
            raise ApiError(409, "already_running", "a scan of this source runs or is queued")
        await _pending_operation(conn, id)
        try:
            await conn.execute(
                text(
                    "UPDATE sources SET removed_at = now(), removed_by = :u, updated_at = now()"
                    " WHERE id = :i"
                ),
                {"u": user.id, "i": id},
            )
        except DBAPIError as exc:
            mapped = _db_error(exc, removing=True)
            if mapped is None:
                raise
            raise mapped from None
        await audit(conn, user.id, "source.remove", "source", id)
        await publish(conn, "source.changed", {"source_id": id, "change": "removed"})
        await publish(conn, "resync", {"reason": "source"})
        row = await _load(conn, id)
    request.app.state.status.invalidate(id)
    _refresh_watcher(request)
    return _source_dict(row, request)


# ---- The server's folders

_KINDS = {"drive", "network_drive", "share", "folder"}


@router.get("/server-folders", operation_id="browseServerFolders", **role("admin"))
async def browse_server_folders(
    user: User, engine: Engine, settings: Config,
    path: Annotated[str | None, Query(min_length=2, max_length=1000)] = None,
) -> dict:
    async with engine.connect() as conn:
        rows = await _others(conn)
    paths = [r["path"] for r in rows if r["removed_at"] is None and r["path"]]
    try:
        got = await src.run_limited(src.list_folders, path, settings, paths)
    except src.SourcePathError as exc:
        raise _path_error(exc) from None
    items = []
    for e in got["entries"]:
        key = src.path_key(e["path"])
        can_add, reason, source_id, removed_id = True, None, None, None
        for r in rows:
            if r["removed_at"] is not None:
                if r["path_key"] == key:
                    removed_id = r["id"]
                continue
            if r["path_key"] == key:
                can_add, reason, source_id = False, "is_source", r["id"]
            elif src.contains(r["path_key"], key):
                can_add, reason, source_id = False, "inside_source", r["id"]
            elif src.contains(key, r["path_key"]):
                can_add, reason, source_id = False, "contains_source", r["id"]
            if not can_add:
                break
        if can_add and src.is_reserved(key, settings):
            can_add, reason = False, "reserved"
        if not can_add:
            removed_id = None
        items.append({
            "name": e["name"], "path": e["path"], "kind": e["kind"], "can_add": can_add,
            "reason": reason, "source_id": source_id, "removed_source_id": removed_id,
        })
    return {"path": got["path"], "parent_path": got["parent_path"], "items": items,
            "truncated": got["truncated"]}
