# ruff: noqa: E501
"""Undo and redo of file operations (docs/architecture.md, "Undo"): the `undo_file_batch` job.

An undo batch (`fs_batches.action = 'undo'`, made by the API) names the batch it reverses in
`undoes_id`. For every `done` operation of that batch that has no done or pending reversal, newest
first, `undo_batch` inserts the reverse operation into the undo batch and runs it:

- `move_file` S to D: a move of the file from D back to S, exactly like a move (transactions A and
  B, `lock_paths`, suppression tokens, no-replace rename, sidecar). Refused with `source_changed`
  if the file is no longer at D with the same content, `destination_exists` if S is taken (the
  other file is never touched), `folder_missing` if S's folder is gone (never created), and
  `source_missing` if the file is gone from disk.
- `create_folder` P: `delete_folder` P, which removes an empty folder and nothing else.
- `delete_folder` P (redo of such an undo): `create_folder` P.

Each operation succeeds or fails on its own; the database checks that each reverse is exact. Redo
is the undo of an undo batch. A failed reversal does not count as undone, so undoing the same batch
again tries it again. No photo file is ever deleted or overwritten here.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import folderops, moves
from .library import PathOutsideLibrary
from .moves import MoveRefused
from .paths import split

log = logging.getLogger("mm.sync.undo")


class UndoRefused(Exception):
    """The job cannot run at all: `bad_batch` (unknown, or not an undo batch)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class UndoResult:
    undoes_id: int  # the operation that was reversed
    operation: str  # of the operation that was reversed
    status: str  # done | failed | skipped (somebody else reversed it first)
    operation_id: int | None = None
    error_code: str | None = None


# ---------------------------------------------------------------- the batch


async def undo_batch(
    engine: AsyncEngine,
    settings: Any,
    batch_id: int,
    *,
    heartbeat: Callable[[dict | None], Awaitable[None]] | None = None,
) -> list[UndoResult]:
    """Run the undo batch `batch_id`. Safe to run again after a crash or a lost lease."""
    if not settings.library_writable:
        raise MoveRefused("library_read_only")
    async with engine.connect() as conn:
        batch = (
            (
                await conn.execute(
                    text("SELECT id, action, undoes_id, job_id, requested_by FROM fs_batches WHERE id = :i"),
                    {"i": batch_id},
                )
            )
            .mappings()
            .first()
        )
    if batch is None or batch["action"] != "undo":
        raise UndoRefused("bad_batch")

    # A run that died left operations pending: finish or fail them first (their reversal of a
    # target counts as tried, so the targets below no longer list them).
    async with engine.connect() as conn:
        pending = (
            (
                await conn.execute(
                    text("SELECT id FROM fs_operations WHERE batch_id = :b AND status = 'pending' ORDER BY id"),
                    {"b": batch_id},
                )
            )
            .scalars()
            .all()
        )
    for op_id in pending:
        await moves.recover_operation(engine, settings, op_id)

    async with engine.connect() as conn:
        tried = (
            await conn.execute(text("SELECT count(*) FROM fs_operations WHERE batch_id = :b"), {"b": batch_id})
        ).scalar_one()
        failed_before = (
            await conn.execute(
                text("SELECT count(*) FROM fs_operations WHERE batch_id = :b AND status = 'failed'"),
                {"b": batch_id},
            )
        ).scalar_one()
        targets = (
            (
                await conn.execute(
                    text(
                        """SELECT t.id, t.operation, t.source_path, t.dest_path, t.content_hash, t.asset_file_id,
                                  t.source_id
                           FROM fs_operations t
                           WHERE t.batch_id = :target AND t.status = 'done'
                             AND NOT EXISTS (SELECT 1 FROM fs_operations r
                                             WHERE r.undoes_id = t.id AND (r.status <> 'failed' OR r.batch_id = :b))
                           ORDER BY t.id DESC"""
                    ),
                    {"target": batch["undoes_id"], "b": batch_id},
                )
            )
            .mappings()
            .all()
        )

    total = tried + len(targets)
    results: list[UndoResult] = []
    failed = failed_before
    for i, t in enumerate(targets):
        res = await _undo_one(engine, settings, dict(t), batch)
        results.append(res)
        failed += res.status == "failed"
        if heartbeat is not None:
            await heartbeat({"done": tried + i + 1, "total": total, "failed": failed})
    return results


async def _undo_one(engine: AsyncEngine, settings: Any, t: dict, batch: Any) -> UndoResult:
    kwargs = {
        "requested_by": batch["requested_by"],
        "batch_id": batch["id"],
        "undoes_id": t["id"],
        "job_id": batch["job_id"],
        "source_id": t["source_id"],  # a reversal stays in the source of the operation it undoes
    }
    if t["operation"] == "move_file":
        return await _undo_move(engine, settings, t, batch)
    if t["operation"] == "create_folder":
        r = await folderops.delete_folder_at(engine, settings, t["dest_path"], **kwargs)
    elif t["operation"] == "delete_folder":
        r = await folderops.create_folder_at(engine, settings, t["dest_path"], **kwargs)
    else:  # the database does not allow other operations in a batch
        return UndoResult(t["id"], t["operation"], "failed", None, "io_error")
    return UndoResult(t["id"], t["operation"], r.status, r.operation_id, r.error_code)


# ---------------------------------------------------------------- moving a file back


async def _undo_move(engine: AsyncEngine, settings: Any, t: dict, batch: Any) -> UndoResult:
    op_id, code = await _undo_move_a(engine, settings, t, batch)
    if code == "skipped":
        return UndoResult(t["id"], "move_file", "skipped")
    if code is not None:
        return UndoResult(t["id"], "move_file", "failed", op_id, code)
    assert op_id is not None
    moves._step("after_pending_commit")
    await moves._transaction_b(engine, settings, op_id)
    moves._step("after_db_commit")
    async with engine.connect() as conn:
        final = (
            await conn.execute(
                text("SELECT status, error_code FROM fs_operations WHERE id = :i"), {"i": op_id}
            )
        ).one()
    return UndoResult(t["id"], "move_file", final.status, op_id, final.error_code)


async def _insert_failed_move(
    conn: AsyncConnection, t: dict, batch: Any, file_id: int | None, code: str, has_sidecar: bool = False
) -> int:
    return (
        await conn.execute(
            text(
                """INSERT INTO fs_operations (operation, status, job_id, batch_id, undoes_id, asset_file_id,
                          source_path, dest_path, content_hash, has_sidecar, requested_by, error_code, finished_at)
                   VALUES ('move_file', 'failed', :j, :b, :u, :f, :s, :d, :h, :x, :r, :c, now()) RETURNING id"""
            ),
            {
                "j": batch["job_id"],
                "b": batch["id"],
                "u": t["id"],
                "f": file_id,
                "s": t["dest_path"],
                "d": t["source_path"],
                "h": bytes(t["content_hash"]),
                "x": has_sidecar,
                "r": batch["requested_by"],
                "c": code,
            },
        )
    ).scalar_one()


async def _undo_move_a(engine: AsyncEngine, settings: Any, t: dict, batch: Any) -> tuple[int | None, str | None]:
    """Transaction A of the reverse move: (pending operation id, None), (failed record id, code),
    or (None, 'skipped') if the operation has been reversed meanwhile."""
    here, back = t["dest_path"], t["source_path"]  # the file is at `here` and goes back to `back`
    back_folder = split(back)[0]
    sid = t["source_id"]
    async with engine.begin() as conn:
        # Locks first, then every check, so the checks cannot be outrun (as in a move).
        await moves._lock_move(conn, here, back)
        if (
            await conn.execute(
                text("SELECT EXISTS (SELECT 1 FROM fs_operations WHERE undoes_id = :t AND status <> 'failed')"),
                {"t": t["id"]},
            )
        ).scalar_one():
            return None, "skipped"
        # The row the move was made for. If it was forgotten (its id is gone), the file now at
        # `here` with the same content counts, because that is where the content was put.
        row = (
            (
                await conn.execute(
                    text(
                        """SELECT af.id, af.status, a.content_hash,
                                  (af.path_key = mm_path_key(CAST(:here AS text)) AND af.root = 'library'
                                   AND af.source_id = :s) AS at_here
                           FROM asset_files af JOIN assets a ON a.id = af.asset_id
                           WHERE (af.id = CAST(:f AS bigint)
                                  OR (CAST(:f AS bigint) IS NULL AND af.root = 'library' AND af.source_id = :s
                                      AND af.path_key = mm_path_key(CAST(:here AS text))))
                           FOR UPDATE OF af"""
                    ),
                    {"f": t["asset_file_id"], "here": here, "s": sid},
                )
            )
            .mappings()
            .first()
        )
        failure: str | None = None
        if row is None or not row["at_here"] or bytes(row["content_hash"]) != bytes(t["content_hash"]):
            failure = "source_changed"  # moved on, replaced or forgotten since
        elif row["status"] != "present":
            failure = "source_missing"
        else:
            folder_row = (
                await conn.execute(
                    text("SELECT id FROM folders WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text))"),
                    {"p": back_folder, "s": sid},
                )
            ).first()
            try:
                view = await moves._view(conn, settings, sid)
                folder_on_disk = await asyncio.to_thread(moves._dir_exists, view, back_folder)
            except (OSError, PathOutsideLibrary):
                folder_on_disk = False
            if folder_row is None or not folder_on_disk:
                failure = "folder_missing"  # never created to undo a move
            elif (
                await conn.execute(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM asset_files WHERE path_key = mm_path_key(CAST(:d AS text)) AND id <> :i AND status = 'present' AND root = 'library' AND source_id = :s)"
                    ),
                    {"d": back, "i": row["id"], "s": sid},
                )
            ).scalar_one():
                failure = "destination_exists"
        file_id = row["id"] if row is not None else None
        if failure is not None:
            return await _insert_failed_move(conn, t, batch, file_id, failure), failure
        try:
            has_sidecar = await asyncio.to_thread(moves._sidecar_exists, await moves._view(conn, settings, sid), here)
        except OSError:
            has_sidecar = False
        try:
            async with conn.begin_nested():
                op_id = (
                    await conn.execute(
                        text(
                            """INSERT INTO fs_operations (operation, job_id, batch_id, undoes_id, asset_file_id,
                                      source_path, dest_path, content_hash, has_sidecar, requested_by)
                               VALUES ('move_file', :j, :b, :u, :f, :s, :d, :h, :x, :r) RETURNING id"""
                        ),
                        {
                            "j": batch["job_id"],
                            "b": batch["id"],
                            "u": t["id"],
                            "f": file_id,
                            "s": here,
                            "d": back,
                            "h": bytes(t["content_hash"]),
                            "x": has_sidecar,
                            "r": batch["requested_by"],
                        },
                    )
                ).scalar_one()
        except IntegrityError as e:
            msg = str(e.orig)
            if "undone_once" in msg:
                return None, "skipped"  # a concurrent undo of the same operation won
            code = "destination_exists" if "pending_dest" in msg else "source_changed"
            return await _insert_failed_move(conn, t, batch, file_id, code), code
        return op_id, None
