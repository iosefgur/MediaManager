# ruff: noqa: E501
"""Creating and removing folders (docs/architecture.md, "Undo").

`create_folder` is what `createFolder` does, and what the redo of a removal does. `delete_folder`
exists only to undo the creation of a folder: it removes an *empty* directory and its `folders` row,
and nothing else. It never deletes a file, never removes a directory that has any entry (QNAP's
`@__thumb` folders included), and never follows a link.

Both follow the move procedure: transaction A locks the paths, checks, and commits a `pending`
operation (the suppression tokens follow by trigger); transaction B locks again, touches the
filesystem and the `folders` table, and marks the operation `done`. `recover_folder_operation`
finishes or fails whatever a crash left pending; running a step twice is harmless.

A folder belongs to one source: every operation names it (`source_id`; a reversal takes it from the
operation it undoes), looks folders and files up in that source only, and reads the disk through
that source's folder.

Locks: the folder's own path and its parent's, in `lock_paths`. Moves lock their destination
folder's path, so a folder cannot be removed while something moves into it.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import events, fsops, moves
from .library import PathOutsideLibrary
from .moves import MoveRefused
from .paths import is_originals_dir, join, path_key, split, storable

log = logging.getLogger("mm.sync.folders")


class FolderRefused(Exception):
    """The request is refused before anything happens. Codes: invalid_name, parent_not_found,
    already_exists, folder_missing."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class FolderResult:
    operation_id: int | None
    status: str  # done | failed | skipped
    error_code: str | None = None
    folder_id: int | None = None
    batch_id: int | None = None


# ---------------------------------------------------------------- disk helpers


def _is_junction(p: str) -> bool:
    return bool(getattr(os.path, "isjunction", lambda _p: False)(p))


def _dir_state(settings: Any, rel: str) -> str:
    """'absent', 'dir' (a real directory under exactly this name) or 'other' (a file, a link, or the
    same name in another spelling, which a case-insensitive share would treat as the same)."""
    d, n = moves._dir_and_name(settings, rel)
    names = fsops.names_in(d)
    if n in names:
        leaf = os.path.join(d, n)
        if os.path.islink(leaf) or _is_junction(leaf) or not os.path.isdir(leaf):
            return "other"
        return "dir"
    key = path_key(n)
    if any(path_key(x) == key for x in names):
        return "other"
    return "absent"


def _entries(settings: Any, rel: str) -> list[str]:
    d, n = moves._dir_and_name(settings, rel)
    return os.listdir(os.path.join(d, n))


def _mkdir(settings: Any, rel: str) -> None:
    d, n = moves._dir_and_name(settings, rel)
    os.mkdir(os.path.join(d, n))  # not makedirs: a missing parent is `folder_missing`, never created
    fsops.sync_dir(d)


def _rmdir(settings: Any, rel: str) -> None:
    d, n = moves._dir_and_name(settings, rel)
    os.rmdir(os.path.join(d, n))  # fails on any entry: this is the whole safety check
    fsops.sync_dir(d)


async def _result(engine: AsyncEngine, op_id: int) -> FolderResult:
    async with engine.connect() as conn:
        r = (
            (
                await conn.execute(
                    text(
                        """SELECT o.status, o.error_code, o.batch_id,
                                  (SELECT f.id FROM folders f WHERE f.source_id = o.source_id
                                                                AND f.path_key = o.dest_path_key) AS folder_id
                           FROM fs_operations o WHERE o.id = :i"""
                    ),
                    {"i": op_id},
                )
            )
            .mappings()
            .one()
        )
    return FolderResult(op_id, r["status"], r["error_code"], r["folder_id"], r["batch_id"])


async def _insert_failed(
    conn: AsyncConnection,
    operation: str,
    path: str,
    code: str,
    *,
    requested_by: int,
    batch_id: int | None,
    undoes_id: int | None,
    job_id: int | None,
    source_id: int | None,
) -> int:
    return (
        await conn.execute(
            text(
                """INSERT INTO fs_operations (operation, status, job_id, batch_id, undoes_id, dest_path,
                          requested_by, error_code, finished_at, source_id)
                   VALUES (:o, 'failed', :j, :b, :u, :d, :r, :c, now(), :s) RETURNING id"""
            ),
            {
                "o": operation, "j": job_id, "b": batch_id, "u": undoes_id, "d": path, "r": requested_by,
                "c": code, "s": source_id,
            },  # fmt: skip
        )
    ).scalar_one()


# ---------------------------------------------------------------- creating


async def _source_of_undone(conn: AsyncConnection, undoes_id: int) -> int:
    return (
        await conn.execute(text("SELECT source_id FROM fs_operations WHERE id = :i"), {"i": undoes_id})
    ).scalar_one()


async def create_folder(
    engine: AsyncEngine, settings: Any, *, parent_id: int, name: str, requested_by: int
) -> FolderResult:
    """`createFolder`: a new empty folder below a visible folder, as a batch of one operation.

    Raises MoveRefused (`library_read_only`) or FolderRefused (`invalid_name`, `parent_not_found`,
    `already_exists`). A failure after the request was accepted is a failed operation in the result.
    """
    if not settings.library_writable:
        raise MoveRefused("library_read_only")
    if not storable(name) or is_originals_dir(name):
        raise FolderRefused("invalid_name")
    async with engine.connect() as conn:
        parent = (
            (
                await conn.execute(
                    text("SELECT relative_path, in_originals, in_scope, parent_id, source_id FROM folders WHERE id = :i"),
                    {"i": parent_id},
                )
            )
            .mappings()
            .first()
        )
    if (
        parent is None
        or parent["in_originals"]
        or (not parent["in_scope"] and parent["parent_id"] is not None)  # hidden by the source's scope
    ):
        raise FolderRefused("parent_not_found")
    return await create_folder_at(
        engine,
        settings,
        join(parent["relative_path"], name),
        requested_by=requested_by,
        source_id=parent["source_id"],
    )


async def create_folder_at(
    engine: AsyncEngine,
    settings: Any,
    path: str,
    *,
    requested_by: int,
    batch_id: int | None = None,
    undoes_id: int | None = None,
    job_id: int | None = None,
    source_id: int | None = None,
) -> FolderResult:
    """Create the folder `path` of a source (its parent must exist). `batch_id`, `undoes_id` and
    `job_id` are given for the redo of a removal; without them the trigger makes a batch of one
    operation. `source_id` is the source of the folder; a redo takes it from the operation it undoes,
    and it may be left out only while exactly one source exists."""
    if not settings.library_writable:
        raise MoveRefused("library_read_only")
    redo = undoes_id is not None
    async with engine.connect() as conn:
        if source_id is None and redo:
            source_id = await _source_of_undone(conn, undoes_id)
        if source_id is None:
            source_id = (await conn.execute(text("SELECT mm_only_source()"))).scalar()
    if source_id is None:
        raise FolderRefused("source_not_named")
    op_id, code = await _create_a(
        engine, settings, path, requested_by=requested_by, batch_id=batch_id, undoes_id=undoes_id,
        job_id=job_id, source_id=source_id,
    )  # fmt: skip
    if code == "skipped":
        return FolderResult(None, "skipped")
    if op_id is None or code is not None:
        if not redo:
            raise FolderRefused("already_exists" if code == "destination_exists" else str(code))
        return await _result(engine, op_id) if op_id is not None else FolderResult(None, "failed", code)
    moves._step("after_pending_commit")
    async with engine.begin() as conn:
        await moves._lock(conn, path, split(path)[0])
        await _finish_create(conn, settings, op_id, recovering=False)
    moves._step("after_db_commit")
    return await _result(engine, op_id)


async def _create_a(
    engine: AsyncEngine,
    settings: Any,
    path: str,
    *,
    requested_by: int,
    batch_id: int | None,
    undoes_id: int | None,
    job_id: int | None,
    source_id: int,
) -> tuple[int | None, str | None]:
    """Transaction A. (pending operation id, None), or (failed record id or None, error code)."""
    parent, _name = split(path)
    redo = undoes_id is not None
    async with engine.begin() as conn:
        await moves._lock(conn, path, parent)
        code: str | None = None
        parent_row = (
            await conn.execute(
                text("SELECT id FROM folders WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text))"),
                {"p": parent, "s": source_id},
            )
        ).first()
        if parent_row is None:
            code = "folder_missing"
        elif (
            await conn.execute(
                text(
                    """SELECT EXISTS (SELECT 1 FROM folders WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text)))
                          OR EXISTS (SELECT 1 FROM asset_files WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text)))"""
                ),
                {"p": path, "s": source_id},
            )
        ).scalar_one():
            code = "destination_exists"
        else:
            try:
                view = await moves._view(conn, settings, source_id)
                parent_ok = await asyncio.to_thread(moves._dir_exists, view, parent)
                state = await asyncio.to_thread(_dir_state, view, path) if parent_ok else "absent"
            except (OSError, PathOutsideLibrary):
                parent_ok, state, code = False, "absent", "io_error"
            if code is None and not parent_ok:
                code = "folder_missing"
            elif code is None and state != "absent":
                code = "destination_exists"
        if code is not None:
            if not redo:
                return None, code
            fid = await _insert_failed(
                conn, "create_folder", path, code,
                requested_by=requested_by, batch_id=batch_id, undoes_id=undoes_id, job_id=job_id,
                source_id=source_id,
            )  # fmt: skip
            return fid, code
        try:
            async with conn.begin_nested():
                op_id = (
                    await conn.execute(
                        text(
                            """INSERT INTO fs_operations (operation, job_id, batch_id, undoes_id, dest_path, requested_by, source_id)
                               VALUES ('create_folder', :j, :b, :u, :d, :r, :s) RETURNING id"""
                        ),
                        {"j": job_id, "b": batch_id, "u": undoes_id, "d": path, "r": requested_by, "s": source_id},
                    )
                ).scalar_one()
        except IntegrityError as e:
            msg = str(e.orig)
            if "undone_once" in msg:
                return None, "skipped"
            if not redo:
                return None, "destination_exists"
            fid = await _insert_failed(
                conn, "create_folder", path, "destination_exists",
                requested_by=requested_by, batch_id=batch_id, undoes_id=undoes_id, job_id=job_id,
                source_id=source_id,
            )  # fmt: skip
            return fid, "destination_exists"
        return op_id, None


async def _finish_create(conn: AsyncConnection, settings: Any, op_id: int, *, recovering: bool) -> None:
    """Transaction B (also recovery): make the directory, then the `folders` row, then `done`."""
    op = (
        (await conn.execute(text("SELECT * FROM fs_operations WHERE id = :i FOR UPDATE"), {"i": op_id}))
        .mappings()
        .one()
    )
    if op["status"] != "pending":
        return
    path = op["dest_path"]
    parent, name = split(path)
    try:
        settings = await moves._view(conn, settings, op["source_id"])
    except OSError:
        await moves._fail_operation(conn, op_id, "io_error")
        return
    parent_row = (
        (
            await conn.execute(
                text(
                    "SELECT id, relative_path FROM folders WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text))"
                ),
                {"p": parent, "s": op["source_id"]},
            )
        )
        .mappings()
        .first()
    )
    if parent_row is None:
        await moves._fail_operation(conn, op_id, "folder_missing")
        return
    try:
        state = await asyncio.to_thread(_dir_state, settings, path)
    except (OSError, PathOutsideLibrary):
        await moves._fail_operation(conn, op_id, "io_error")
        return
    if state == "other" or (state == "dir" and not recovering):
        await moves._fail_operation(conn, op_id, "destination_exists")
        return
    if state == "absent":
        moves._step("before_mkdir")
        try:
            await asyncio.to_thread(_mkdir, settings, path)
        except FileExistsError:
            await moves._fail_operation(conn, op_id, "destination_exists")
            return
        except FileNotFoundError:
            await moves._fail_operation(conn, op_id, "folder_missing")
            return
        except (OSError, PathOutsideLibrary):
            await moves._fail_operation(conn, op_id, "io_error")
            return
        moves._step("after_mkdir")
    # state == 'dir' while recovering: made before the crash (or by somebody just now): adopt it.
    await conn.execute(
        text(
            """INSERT INTO folders (source_id, parent_id, parent_path, name) VALUES (:s, :pi, :pp, :n)
               ON CONFLICT (source_id, path_key) DO NOTHING"""
        ),
        {"s": op["source_id"], "pi": parent_row["id"], "pp": parent_row["relative_path"], "n": name},
    )
    await events.notify(conn, "resync", {"reason": "bulk_change"})
    moves._step("before_db_commit")
    await conn.execute(
        text("UPDATE fs_operations SET status = 'done', finished_at = now() WHERE id = :i"), {"i": op_id}
    )


# ---------------------------------------------------------------- removing (only to undo a creation)


async def delete_folder_at(
    engine: AsyncEngine,
    settings: Any,
    path: str,
    *,
    requested_by: int,
    batch_id: int,
    undoes_id: int,
    job_id: int | None = None,
    source_id: int | None = None,
) -> FolderResult:
    """Remove the empty folder `path`, as the reversal of operation `undoes_id` (a `create_folder`).
    The folder is in the source of that operation (`source_id` may repeat it).

    Fails with `folder_not_empty` if the source knows any folder or file in it (present or
    missing), if a move into it is pending, or if the directory has any entry.
    """
    if not settings.library_writable:
        raise MoveRefused("library_read_only")
    async with engine.begin() as conn:
        if source_id is None:
            source_id = await _source_of_undone(conn, undoes_id)
        await moves._lock(conn, path)
        code = await _not_empty_in_database(conn, path, source_id, exclude_op=None)
        if code is not None:
            fid = await _insert_failed(
                conn, "delete_folder", path, code,
                requested_by=requested_by, batch_id=batch_id, undoes_id=undoes_id, job_id=job_id,
                source_id=source_id,
            )  # fmt: skip
            return FolderResult(fid, "failed", code, batch_id=batch_id)
        try:
            async with conn.begin_nested():
                op_id = (
                    await conn.execute(
                        text(
                            """INSERT INTO fs_operations (operation, job_id, batch_id, undoes_id, dest_path, requested_by, source_id)
                               VALUES ('delete_folder', :j, :b, :u, :d, :r, :s) RETURNING id"""
                        ),
                        {"j": job_id, "b": batch_id, "u": undoes_id, "d": path, "r": requested_by, "s": source_id},
                    )
                ).scalar_one()
        except IntegrityError as e:
            if "undone_once" in str(e.orig):
                return FolderResult(None, "skipped", batch_id=batch_id)
            fid = await _insert_failed(
                conn, "delete_folder", path, "folder_not_empty",
                requested_by=requested_by, batch_id=batch_id, undoes_id=undoes_id, job_id=job_id,
                source_id=source_id,
            )  # fmt: skip
            return FolderResult(fid, "failed", "folder_not_empty", batch_id=batch_id)
    moves._step("after_pending_commit")
    async with engine.begin() as conn:
        await moves._lock(conn, path)
        await _finish_delete(conn, settings, op_id)
    moves._step("after_db_commit")
    return await _result(engine, op_id)


async def _not_empty_in_database(
    conn: AsyncConnection, path: str, source_id: int, exclude_op: int | None
) -> str | None:
    """`folder_not_empty` if the source holds anything in the folder: a folder, a file (present or
    missing), or a pending operation that would put something there."""
    found = (
        await conn.execute(
            text(
                """SELECT EXISTS (SELECT 1 FROM folders c JOIN folders f ON c.parent_id = f.id
                                  WHERE f.source_id = :s AND f.path_key = mm_path_key(CAST(:p AS text)))
                       OR EXISTS (SELECT 1 FROM asset_files x JOIN folders f ON x.folder_id = f.id
                                  WHERE f.source_id = :s AND f.path_key = mm_path_key(CAST(:p AS text)))
                       OR EXISTS (SELECT 1 FROM fs_operations o
                                  WHERE o.status = 'pending' AND o.source_id = :s
                                    AND o.id IS DISTINCT FROM CAST(:x AS bigint)
                                    AND left(o.dest_path_key, length(mm_path_key(CAST(:p AS text))) + 1)
                                        = mm_path_key(CAST(:p AS text)) || '/')"""
            ),
            {"p": path, "x": exclude_op, "s": source_id},
        )
    ).scalar_one()
    return "folder_not_empty" if found else None


async def _finish_delete(conn: AsyncConnection, settings: Any, op_id: int) -> None:
    """Transaction B and recovery alike. Directory absent: delete the row and finish. Present and
    empty: remove it. Anything else: fail with `folder_not_empty` and touch nothing."""
    op = (
        (await conn.execute(text("SELECT * FROM fs_operations WHERE id = :i FOR UPDATE"), {"i": op_id}))
        .mappings()
        .one()
    )
    if op["status"] != "pending":
        return
    path = op["dest_path"]
    try:
        settings = await moves._view(conn, settings, op["source_id"])
    except OSError:
        await moves._fail_operation(conn, op_id, "io_error")
        return
    if await _not_empty_in_database(conn, path, op["source_id"], exclude_op=op_id) is not None:
        await moves._fail_operation(conn, op_id, "folder_not_empty")
        return
    try:
        state = await asyncio.to_thread(_dir_state, settings, path)
    except (OSError, PathOutsideLibrary):
        await moves._fail_operation(conn, op_id, "io_error")
        return
    if state == "other":
        await moves._fail_operation(conn, op_id, "io_error")  # a file or link where the folder was
        return
    if state == "dir":
        try:
            entries = await asyncio.to_thread(_entries, settings, path)
        except OSError:
            await moves._fail_operation(conn, op_id, "io_error")
            return
        if entries:
            await moves._fail_operation(conn, op_id, "folder_not_empty")
            return
        moves._step("before_rmdir")
        try:
            await asyncio.to_thread(_rmdir, settings, path)
        except FileNotFoundError:
            pass  # gone already: that is what we wanted
        except OSError as e:
            code = "folder_not_empty" if e.errno in (errno.ENOTEMPTY, errno.EEXIST) else "io_error"
            await moves._fail_operation(conn, op_id, code)
            return
        moves._step("after_rmdir")
    await conn.execute(
        text(
            "DELETE FROM folders WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text)) AND parent_id IS NOT NULL"
        ),
        {"p": path, "s": op["source_id"]},
    )
    await events.notify(conn, "resync", {"reason": "bulk_change"})
    moves._step("before_db_commit")
    await conn.execute(
        text("UPDATE fs_operations SET status = 'done', finished_at = now() WHERE id = :i"), {"i": op_id}
    )


# ---------------------------------------------------------------- recovery


async def recover_folder_operation(
    conn: AsyncConnection, settings: Any, operation: str, op_id: int, path: str
) -> None:
    """Called by `moves.recover_operation` inside its transaction, tokens already extended."""
    if operation == "delete_folder":
        await moves._lock(conn, path)
        await _finish_delete(conn, settings, op_id)
    else:
        await moves._lock(conn, path, split(path)[0])
        await _finish_create(conn, settings, op_id, recovering=True)
