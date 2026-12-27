"""Files: folders and duplicates."""

from __future__ import annotations

import asyncio
import os
import unicodedata
import uuid
from typing import Annotated, Literal

from fastapi import Query
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from backend.api.common import (
    Body,
    Id,
    PageCursor,
    PageLimit,
    PathId,
    QueryId,
    Revision,
    audit,
    decode_cursor,
    encode_cursor,
    fingerprint,
)
from backend.api.errors import ApiError
from backend.api.filters import SUMMARY_COLUMNS, SUMMARY_JOIN, summary_dict
from backend.api.guard import Config, Engine, User, new_router, role
from backend.core.jobs import enqueue
from backend.core.serialize import iso
from backend.core.visibility import visible_file

router = new_router()


def _folder_dict(r) -> dict:
    return {
        k: r[k]
        for k in ("id", "source_id", "parent_id", "name", "relative_path", "folder_count", "asset_count",
                  "total_file_count", "total_bytes", "total_local_file_count", "total_local_bytes")
    }


@router.get("/folders", operation_id="listFolders", **role("member"))
async def list_folders(user: User, engine: Engine, parent_id: QueryId = None) -> dict:
    """Visible subfolders with counts and totals, computed per request by `folder_children` (0016).
    Without `parent_id`: the root folder of every source in use, named with the source's name."""
    async with engine.connect() as conn:
        if parent_id is not None:
            row = (
                await conn.execute(
                    text(
                        "SELECT f.in_originals, s.removed_at IS NOT NULL AS removed,"
                        " (NOT f.in_scope AND f.parent_id IS NOT NULL) AS out_of_scope FROM folders f"
                        " JOIN sources s ON s.id = f.source_id WHERE f.id = :id"
                    ),
                    {"id": parent_id},
                )
            ).first()
            # a hidden folder, or one of a removed source, does not exist for clients
            if row is None or row.in_originals or row.removed or row.out_of_scope:
                raise ApiError(404, "not_found", "no such folder")
        rows = await conn.execute(
            text("SELECT * FROM folder_children(:p) ORDER BY lower(name), id"), {"p": parent_id}
        )
        return {"items": [_folder_dict(r) for r in rows.mappings()]}


@router.get("/duplicates", operation_id="listDuplicates", **role("member"))
async def list_duplicates(
    user: User,
    engine: Engine,
    cursor: Annotated[str | None, Query(max_length=2000)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict:
    fp = fingerprint("duplicates")
    after = decode_cursor(cursor, fp, "none")
    last = after[1] if after else 0
    async with engine.connect() as conn:
        ids = list(
            (
                await conn.execute(
                    text(
                        f"SELECT asset_id FROM asset_files WHERE status = 'present' AND {visible_file()}"
                        " AND asset_id > :after GROUP BY asset_id HAVING count(*) > 1"
                        " ORDER BY asset_id LIMIT :lim"
                    ),
                    {"after": last, "lim": limit + 1},
                )
            ).scalars()
        )
        page = ids[:limit]
        assets = (
            await conn.execute(
                text(
                    f"SELECT {SUMMARY_COLUMNS} FROM assets a {SUMMARY_JOIN}"
                    " WHERE a.id = ANY(CAST(:ids AS bigint[])) ORDER BY a.id"
                ),
                {"ids": page, "uid": user.id},
            )
        ).mappings().all()
        files = (
            await conn.execute(
                text(
                    "SELECT asset_id, id, source_id, root, folder_id, file_name, relative_path, status,"
                    f" revision FROM asset_files WHERE status = 'present' AND {visible_file()}"
                    " AND asset_id = ANY(CAST(:ids AS bigint[])) ORDER BY asset_id, id"
                ),
                {"ids": page},
            )
        ).mappings().all()
    by_asset: dict[int, list[dict]] = {}
    for f in files:
        by_asset.setdefault(f["asset_id"], []).append({k: v for k, v in f.items() if k != "asset_id"})
    return {
        "items": [{"asset": summary_dict(a), "files": by_asset.get(a["id"], [])} for a in assets],
        "next_cursor": encode_cursor(fp, None, page[-1]) if len(ids) > limit else None,
    }



# ---- Moving files (the job itself is in backend/sync)

FileName = Annotated[
    str,
    Field(min_length=1, max_length=255, pattern=r'^[^/\\:*?"<>|\x00-\x1f]*[^/\\:*?"<>|\x00-\x1f. ]$'),
]


class MoveItem(Body):
    file_id: Id
    revision: Revision
    folder_id: Id
    new_name: FileName | None = None


class MoveBody(Body):
    moves: Annotated[list[MoveItem], Field(min_length=1, max_length=500)]


def _ext(name: str) -> str:
    return name.rpartition(".")[2].lower() if "." in name else ""


@router.post("/file-moves", operation_id="moveFiles", status_code=202, **role("admin"))
async def move_files(body: MoveBody, user: User, engine: Engine, settings: Config) -> dict:
    if not settings.library_writable:
        raise ApiError(409, "library_read_only", "changes to the library are switched off")
    for m in body.moves:
        if m.new_name is not None and len(m.new_name.encode()) > 255:
            raise ApiError(422, "validation_failed", "new_name is too long")
    async with engine.begin() as conn:
        files = {
            r["id"]: r
            for r in (
                await conn.execute(
                    text(
                        "SELECT id, source_id, file_name, revision, status FROM asset_files"
                        " WHERE id = ANY(CAST(:ids AS bigint[]))"
                        " AND source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)"
                    ),
                    {"ids": [m.file_id for m in body.moves]},
                )
            ).mappings()
        }
        folders = {  # a hidden folder is not a destination (404, as if it did not exist)
            r["id"]: r["source_id"]
            for r in (
                await conn.execute(
                    text(
                        "SELECT id, source_id FROM folders WHERE id = ANY(CAST(:ids AS bigint[]))"
                        " AND NOT in_originals AND (in_scope OR parent_id IS NULL)"
                        " AND source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)"
                    ),
                    {"ids": [m.folder_id for m in body.moves]},
                )
            ).mappings()
        }
        targets: set[tuple[int, str]] = set()
        for m in body.moves:  # the whole request is checked before anything is queued
            f = files.get(m.file_id)
            if f is None or m.folder_id not in folders:
                raise ApiError(404, "not_found", "unknown file or folder")
            if m.new_name is not None and _ext(m.new_name) != _ext(f["file_name"]):
                raise ApiError(422, "validation_failed", "a rename cannot change the extension")
            if folders[m.folder_id] != f["source_id"]:
                raise ApiError(409, "other_source", "a file moves only within its own source folder")
        for m in body.moves:
            f = files[m.file_id]
            if f["revision"] != m.revision:
                raise ApiError(
                    409, "revision_conflict", "the file changed",
                    {"current_revision": f["revision"], "file_id": m.file_id},
                )
            key = (m.folder_id, unicodedata.normalize("NFC", m.new_name or f["file_name"]).casefold())
            if key in targets:
                raise ApiError(409, "conflict", "two files would get the same path")
            targets.add(key)
        payload = {
            "moves": [
                {k: v for k, v in m.model_dump().items() if v is not None} for m in body.moves
            ]
        }
        job_id = await enqueue(
            conn, "move_files", f"request:{uuid.uuid4()}", payload=payload, created_by=user.id
        )
        # The batch is made with the job, so the operations the job inserts find it (trigger
        # fs_operations_batch) and the client can undo the whole request.
        batch_id = (
            await conn.execute(
                text(
                    "INSERT INTO fs_batches (action, job_id, requested_by)"
                    " VALUES ('move', :j, :u) RETURNING id"
                ),
                {"j": job_id, "u": user.id},
            )
        ).scalar_one()
        await audit(conn, user.id, "files.move", "job", job_id, {"count": len(body.moves)})
    return {"job_id": job_id, "batch_id": batch_id}


# ---- New folder (done here, not in a job: one directory, one operation)


def _library_error(settings) -> ApiError | None:
    if not settings.library_writable:
        return ApiError(409, "library_read_only", "changes to the library are switched off")
    return None


class CreateFolderBody(Body):
    parent_id: Id
    name: FileName


async def _fail_operation(engine, op_id: int, code: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE fs_operations SET status = 'failed', error_code = :c, finished_at = now()"
                " WHERE id = :i AND status = 'pending'"
            ),
            {"c": code, "i": op_id},
        )


def _make_directory(settings, parent_path: str, name: str) -> str | None:
    """Create one directory without replacing anything. Returns an error code, or None."""
    from backend.sync import fsops
    from backend.sync.library import PathOutsideLibrary, real_root, resolve

    try:
        parent_abs = str(resolve(settings, parent_path)) if parent_path else real_root(settings)
        if not os.path.isdir(parent_abs):
            return "folder_missing"
        wanted = unicodedata.normalize("NFC", name).casefold()
        if any(unicodedata.normalize("NFC", n).casefold() == wanted for n in fsops.names_in(parent_abs)):
            return "destination_exists"
        target = os.path.join(parent_abs, name)
        os.mkdir(target)
        fsops.sync_dir(parent_abs)
    except FileExistsError:
        return "destination_exists"
    except (PathOutsideLibrary, OSError):
        return "io_error"
    return None


@router.post("/folders", operation_id="createFolder", status_code=201, **role("admin"))
async def create_folder(body: CreateFolderBody, user: User, engine: Engine, settings: Config) -> dict:
    from backend.sync.library import view_for
    from backend.sync.paths import is_ignored_dir_name, is_originals_dir, join, storable, year_folder

    if (err := _library_error(settings)) is not None:
        raise err
    name = body.name
    if is_originals_dir(name.strip()):
        raise ApiError(422, "validation_failed", "this name is not allowed")
    if not storable(name) or is_ignored_dir_name(name):
        raise ApiError(422, "validation_failed", "this name is not allowed")
    # Transaction A: lock the parent and the new path, record the operation, commit.
    async with engine.begin() as conn:
        parent = (
            await conn.execute(
                text(
                    "SELECT f.id, f.relative_path, f.in_originals, f.source_id, s.removed_at, s.path,"
                    " (NOT f.in_scope AND f.parent_id IS NOT NULL) AS out_of_scope,"
                    " s.output_dir, s.scope, s.first_year FROM folders f"
                    " JOIN sources s ON s.id = f.source_id WHERE f.id = :i"
                ),
                {"i": body.parent_id},
            )
        ).mappings().first()
        if (parent is None or parent["in_originals"] or parent["removed_at"] is not None
                or parent["out_of_scope"]):
            raise ApiError(404, "not_found", "no such folder")
        if (
            parent["relative_path"] == ""
            and parent["scope"] == "year_folders"
            and not year_folder(name, parent["first_year"], None)
        ):
            raise ApiError(422, "validation_failed", "a top-level folder must be a year")
        new_path = join(parent["relative_path"], name)
        await conn.execute(
            text("SELECT lock_paths(CAST(:a AS text), CAST(:b AS text))"),
            {"a": parent["relative_path"], "b": new_path},
        )
        still_there = (
            await conn.execute(text("SELECT 1 FROM folders WHERE id = :i"), {"i": body.parent_id})
        ).first()
        taken = (
            await conn.execute(
                text(
                    "SELECT 1 FROM folders WHERE source_id = :s"
                    " AND path_key = mm_path_key(CAST(:p AS text))"
                ),
                {"p": new_path, "s": parent["source_id"]},
            )
        ).first()
        if still_there is None:
            raise ApiError(404, "not_found", "no such folder")
        if taken is not None:
            raise ApiError(409, "already_exists", "a folder with that name exists")
        try:
            batch_id = (
                await conn.execute(
                    text(
                        "INSERT INTO fs_batches (action, requested_by) VALUES ('create_folder', :u)"
                        " RETURNING id"
                    ),
                    {"u": user.id},
                )
            ).scalar_one()
            op_id = (
                await conn.execute(
                    text(
                        "INSERT INTO fs_operations (source_id, operation, dest_path, requested_by, batch_id)"
                        " VALUES (:s, 'create_folder', :d, :u, :b) RETURNING id"
                    ),
                    {"s": parent["source_id"], "d": new_path, "u": user.id, "b": batch_id},
                )
            ).scalar_one()
        except IntegrityError as exc:  # another creation of the same path is pending
            raise ApiError(409, "already_exists", "a folder with that name is being created") from exc
        await audit(conn, user.id, "folder.create", "fs_batch", batch_id)
    # The directory.
    view = view_for(settings, {"path": parent["path"], "output_dir": parent["output_dir"]})
    code = await asyncio.to_thread(_make_directory, view, parent["relative_path"], name)
    if code is not None:
        await _fail_operation(engine, op_id, code)
        if code == "destination_exists":
            raise ApiError(409, "already_exists", "a folder with that name exists")
        raise ApiError(409, "library_unavailable", "the library cannot be reached")
    # Transaction B: the library knows the folder, the operation is done.
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT lock_paths(CAST(:a AS text), CAST(:b AS text))"),
            {"a": parent["relative_path"], "b": new_path},
        )
        row = (
            await conn.execute(
                text(
                    "INSERT INTO folders (source_id, parent_id, parent_path, name) VALUES (:s, :p, :pp, :n)"
                    " ON CONFLICT (source_id, path_key) DO NOTHING RETURNING id, relative_path"
                ),
                {"s": parent["source_id"], "p": parent["id"], "pp": parent["relative_path"], "n": name},
            )
        ).mappings().first()
        if row is None:  # a scan found it first
            row = (
                await conn.execute(
                    text(
                        "SELECT id, relative_path FROM folders"
                        " WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text))"
                    ),
                    {"p": new_path, "s": parent["source_id"]},
                )
            ).mappings().one()
        await conn.execute(
            text(
                "UPDATE fs_operations SET status = 'done', finished_at = now()"
                " WHERE id = :i AND status = 'pending'"
            ),
            {"i": op_id},
        )
    return {
        "id": row["id"], "source_id": parent["source_id"], "parent_id": parent["id"], "name": name,
        "relative_path": row["relative_path"],
        "folder_count": 0, "asset_count": 0, "total_file_count": 0, "total_bytes": 0,
        "total_local_file_count": 0, "total_local_bytes": 0,
        "batch_id": batch_id,
    }


# ---- File operation log and batches (admin)


def _operation_dict(r) -> dict:
    return {
        "id": r["id"], "source_id": r["source_id"], "operation": r["operation"], "status": r["status"],
        "batch_id": r["batch_id"],
        "undoes_id": r["undoes_id"], "file_id": r["asset_file_id"], "source_path": r["source_path"],
        "dest_path": r["dest_path"], "error_code": r["error_code"], "requested_by": r["requested_by"],
        "created_at": iso(r["created_at"]), "finished_at": iso(r["finished_at"]),
    }


@router.get("/file-operations", operation_id="listFileOperations", **role("admin"))
async def list_file_operations(
    user: User,
    engine: Engine,
    job_id: QueryId = None,
    batch_id: QueryId = None,
    status: Annotated[Literal["pending", "done", "failed"] | None, Query()] = None,
    cursor: PageCursor = None,
    limit: PageLimit = 100,
) -> dict:
    fp = fingerprint("file-operations", job_id, batch_id, status)
    after = decode_cursor(cursor, fp, "none")
    where, p = [], {"lim": limit + 1}
    for column, value, name in (
        ("job_id", job_id, "j"),
        ("batch_id", batch_id, "b"),
        ("status", status, "s"),
    ):
        if value is not None:
            where.append(f"{column} = :{name}")  # columns are constants
            p[name] = value
    if after is not None:
        where.append("id < :after")
        p["after"] = after[1]
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, source_id, operation, status, batch_id, undoes_id, asset_file_id,"
                    " source_path,"
                    " dest_path, error_code, requested_by, created_at, finished_at FROM fs_operations"
                    f" WHERE {' AND '.join(where) or 'true'} ORDER BY id DESC LIMIT :lim"
                ),
                p,
            )
        ).mappings().all()
    page = rows[:limit]
    return {
        "items": [_operation_dict(r) for r in page],
        "next_cursor": encode_cursor(fp, None, page[-1]["id"]) if len(rows) > limit else None,
    }


# A batch, or an undo of it, has a job that is queued or running.
_LIVE = """(EXISTS (SELECT 1 FROM jobs j WHERE j.id = b.job_id AND j.status IN ('queued', 'running'))
  OR EXISTS (SELECT 1 FROM fs_batches u JOIN jobs j ON j.id = u.job_id
             WHERE u.undoes_id = b.id AND j.status IN ('queued', 'running')))"""
_NOT_UNDONE = """NOT EXISTS (SELECT 1 FROM fs_operations r WHERE r.undoes_id = o.id
                            AND r.status IN ('done', 'pending'))"""
_BATCH_SQL = f"""
SELECT b.id, b.action, b.undoes_id, b.job_id, b.requested_by, b.created_at,
  c.files, c.folders, c.pending, c.done, c.failed, c.undone,
  (c.open > 0 AND NOT {_LIVE}) AS undoable
FROM fs_batches b
CROSS JOIN LATERAL (
  SELECT count(*) FILTER (WHERE o.operation IN ('move_file', 'create_file')) AS files,
         count(*) FILTER (WHERE o.operation IN ('create_folder', 'delete_folder')) AS folders,
         count(*) FILTER (WHERE o.status = 'pending') AS pending,
         count(*) FILTER (WHERE o.status = 'done') AS done,
         count(*) FILTER (WHERE o.status = 'failed') AS failed,
         count(*) FILTER (WHERE o.status = 'done' AND EXISTS (
           SELECT 1 FROM fs_operations r WHERE r.undoes_id = o.id AND r.status = 'done')) AS undone,
         count(*) FILTER (WHERE o.status = 'done' AND {_NOT_UNDONE}) AS open
  FROM fs_operations o WHERE o.batch_id = b.id) c
"""


@router.get("/file-batches", operation_id="listFileBatches", **role("admin"))
async def list_file_batches(
    user: User, engine: Engine, cursor: PageCursor = None, limit: PageLimit = 100
) -> dict:
    fp = fingerprint("file-batches")
    after = decode_cursor(cursor, fp, "none")
    async with engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    _BATCH_SQL + " WHERE (CAST(:after AS bigint) IS NULL OR b.id < :after)"
                    " ORDER BY b.id DESC LIMIT :lim"
                ),
                {"after": None if after is None else after[1], "lim": limit + 1},
            )
        ).mappings().all()
    page = rows[:limit]
    return {
        "items": [
            {
                "id": r["id"], "action": r["action"], "undoes_id": r["undoes_id"], "job_id": r["job_id"],
                "requested_by": r["requested_by"], "created_at": iso(r["created_at"]),
                "counts": {k: r[k] for k in ("files", "folders", "pending", "done", "failed", "undone")},
                "undoable": bool(r["undoable"]),
            }
            for r in page
        ],
        "next_cursor": encode_cursor(fp, None, page[-1]["id"]) if len(rows) > limit else None,
    }


@router.post("/file-batches/{id}/undo", operation_id="undoFileBatch", status_code=202, **role("admin"))
async def undo_file_batch(id: PathId, user: User, engine: Engine, settings: Config) -> dict:
    if (err := _library_error(settings)) is not None:
        raise err
    from backend.sync.library import real_root, view_for

    async with engine.connect() as conn:
        used = (
            await conn.execute(
                text(
                    "SELECT DISTINCT s.id, s.path, s.output_dir, s.removed_at IS NOT NULL AS removed"
                    " FROM fs_operations o JOIN sources s ON s.id = o.source_id WHERE o.batch_id = :b"
                ),
                {"b": id},
            )
        ).mappings().all()
    if any(u["removed"] for u in used):
        raise ApiError(404, "not_found", "no such batch")
    try:
        for u in used:  # every source the batch touched must be reachable
            view = view_for(settings, {"path": u["path"], "output_dir": u["output_dir"]})
            await asyncio.to_thread(real_root, view)
    except OSError as exc:
        raise ApiError(409, "library_unavailable", "the library cannot be reached") from exc
    async with engine.begin() as conn:
        # Two undo requests for one batch queue one after the other.
        target = (
            await conn.execute(text("SELECT id FROM fs_batches WHERE id = :i FOR UPDATE"), {"i": id})
        ).first()
        if target is None:
            raise ApiError(404, "not_found", "no such batch")
        row = (
            await conn.execute(
                text(
                    "SELECT (" + _LIVE + ") AS live, EXISTS (SELECT 1 FROM fs_operations o"
                    f" WHERE o.batch_id = b.id AND o.status = 'done' AND {_NOT_UNDONE}) AS open"
                    " FROM fs_batches b WHERE b.id = :i"
                ),
                {"i": id},
            )
        ).mappings().one()
        if row["live"]:
            raise ApiError(409, "already_running", "this batch, or an undo of it, is still running")
        if not row["open"]:
            raise ApiError(409, "nothing_to_undo", "every operation of this batch is already undone")
        new_id = (
            await conn.execute(
                text(
                    "INSERT INTO fs_batches (action, undoes_id, requested_by)"
                    " VALUES ('undo', :t, :u) RETURNING id"
                ),
                {"t": id, "u": user.id},
            )
        ).scalar_one()
        job_id = await enqueue(
            conn, "undo_file_batch", f"batch:{id}", payload={"batch_id": new_id}, created_by=user.id
        )
        await conn.execute(
            text("UPDATE fs_batches SET job_id = :j WHERE id = :b"), {"j": job_id, "b": new_id}
        )
        await audit(conn, user.id, "files.undo", "fs_batch", id, {"undo_batch": new_id})
    return {"job_id": job_id, "batch_id": new_id}
