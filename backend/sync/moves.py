# ruff: noqa: E501
"""Safe moves and renames (docs/architecture.md, "Moving a file"), and recovery after a crash.

1. Transaction A: lock the paths, check the row and its revision, insert a `pending` operation
   (suppression tokens follow by trigger), commit.
2. Transaction B: lock the paths again, lock the operation, check it is still pending and the
   source unchanged, rename without replacing, then the sidecar, sync the folders, update
   `asset_files`, mark the operation `done`, commit.

Every step can be interrupted. `recover_pending` reads the filesystem and finishes or fails each
pending operation. Nothing here ever overwrites a file. Logs carry ids and codes, never paths.

A move stays inside one source (docs/architecture.md "Sources"): the file, both paths and the
destination folder are in the source of the file, the operation carries its `source_id`, and the
disk is read through the folder of that source (`_view`), never through `settings.library_root`.
Every path lookup below names the source.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import events, fsops, visibility
from .hashing import hash_file
from .library import PathOutsideLibrary, load_source, real_root, resolve, view_for
from .paths import asset_type_for, extension, join, mime_for, path_key, split, storable

log = logging.getLogger("mm.sync.moves")

# Test hook: called with a step name at every point where a crash is interesting. A hook that
# raises simulates the process dying there (use a BaseException so nothing catches it).
STEP_HOOK: Callable[[str], None] | None = None

STEPS = (
    "after_pending_commit",  # operation recorded, nothing on disk yet
    "before_rename",
    "after_link",  # only on the link fallback: both names exist
    "after_rename",
    "after_sidecar",
    "after_fsync",
    "before_db_commit",  # database updated in the transaction, not committed
    "after_db_commit",
)


def _step(name: str) -> None:
    if STEP_HOOK is not None:
        STEP_HOOK(name)


class MoveRefused(Exception):
    """The whole request is refused before anything happens (for example, library is read-only)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class MoveRequest:
    file_id: int
    revision: int
    folder_id: int
    new_name: str | None = None


@dataclass
class MoveResult:
    file_id: int
    status: str  # done | failed | unchanged
    operation_id: int | None = None
    error_code: str | None = None


class _Fail(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------- helpers


async def _view(conn: AsyncConnection, settings: Any, source_id: int, root: str = "library") -> Any:
    """Settings whose `library_root` is the folder of `root` of the source. Raises OSError if the
    source is unknown, removed, or has no path (nothing is then done for it)."""
    src = await load_source(conn, source_id)
    if src is None or src.removed:
        raise OSError("the source is not in use")
    return view_for(settings, src, root)


def _dir_and_name(settings: Any, rel: str) -> tuple[str, str]:
    parent, name = split(rel)
    directory = str(resolve(settings, parent)) if parent else real_root(settings)
    return directory, name


def _abs_exact(settings: Any, rel: str) -> str:
    d, n = _dir_and_name(settings, rel)
    return os.path.join(d, n)


async def _lock(conn: AsyncConnection, *paths: str) -> None:
    """`lock_paths` for these paths (the library root, '', is never locked)."""
    paths = tuple(p for p in paths if p)
    if not paths:
        return
    await conn.execute(
        text("SELECT lock_paths(" + ", ".join(f"CAST(:p{i} AS text)" for i in range(len(paths))) + ")"),
        {f"p{i}": p for i, p in enumerate(paths)},
    )


async def _lock_move(conn: AsyncConnection, source: str, dest: str) -> None:
    """The locks of one move: both paths and the destination folder, so a folder cannot be
    removed (undo of its creation) while something moves into it."""
    await _lock(conn, source, dest, split(dest)[0])


async def _record_failed(
    engine: AsyncEngine,
    *,
    job_id: int | None,
    requested_by: int,
    file_row: Any,
    source: str,
    dest: str,
    code: str,
) -> int:
    async with engine.begin() as conn:
        return (
            await conn.execute(
                text(
                    """INSERT INTO fs_operations (operation, status, job_id, asset_file_id, source_path,
                              dest_path, content_hash, requested_by, error_code, finished_at)
                       VALUES ('move_file', 'failed', :j, :f, :s, :d, :h, :u, :c, now()) RETURNING id"""
                ),
                {
                    "j": job_id,
                    "f": file_row["id"],
                    "s": source,
                    "d": dest,
                    "h": file_row["content_hash"],
                    "u": requested_by,
                    "c": code,
                },
            )
        ).scalar_one()


# ---------------------------------------------------------------- the request


async def move_files(
    engine: AsyncEngine,
    settings: Any,
    moves: list[MoveRequest],
    *,
    requested_by: int,
    job_id: int | None = None,
    heartbeat: Callable[[dict | None], Awaitable[None]] | None = None,
) -> list[MoveResult]:
    """Move or rename each file on its own. One failure does not stop the others."""
    if not settings.library_writable:
        raise MoveRefused("library_read_only")
    results: list[MoveResult] = []
    for i, req in enumerate(moves):
        results.append(await _move_one(engine, settings, req, requested_by=requested_by, job_id=job_id))
        if heartbeat is not None:
            failed = sum(1 for r in results if r.status == "failed")
            await heartbeat({"done": i + 1, "total": len(moves), "failed": failed})
    return results


async def _move_one(
    engine: AsyncEngine, settings: Any, req: MoveRequest, *, requested_by: int, job_id: int | None
) -> MoveResult:
    # A job that runs again must not repeat what an earlier run did.
    if job_id is not None:
        async with engine.connect() as conn:
            prior = (
                await conn.execute(
                    text(
                        """SELECT id, status, error_code FROM fs_operations
                           WHERE job_id = :j AND asset_file_id = :f ORDER BY id DESC LIMIT 1"""
                    ),
                    {"j": job_id, "f": req.file_id},
                )
            ).first()
        if prior is not None:
            if prior.status == "pending":
                await recover_operation(engine, settings, prior.id)
                async with engine.connect() as conn:
                    prior = (
                        await conn.execute(
                            text("SELECT id, status, error_code FROM fs_operations WHERE id = :i"),
                            {"i": prior.id},
                        )
                    ).one()
            return MoveResult(req.file_id, prior.status, prior.id, prior.error_code)

    # Transaction A.
    async with engine.connect() as conn:
        src_row = (
            await conn.execute(
                text("SELECT relative_path, source_id FROM asset_files WHERE id = :i"), {"i": req.file_id}
            )
        ).first()
        if src_row is not None:
            try:
                settings = await _view(conn, settings, src_row.source_id)
            except OSError:
                return MoveResult(req.file_id, "failed", None, "io_error")
    if src_row is None:
        return MoveResult(req.file_id, "failed", None, "source_missing")

    try:
        op_id, _dest = await _transaction_a(
            engine, settings, req, src_row.relative_path, requested_by=requested_by, job_id=job_id
        )
    except _FailedWithRecord as f:
        return MoveResult(req.file_id, "failed", f.op_id, f.code)
    except _NoChange:
        return MoveResult(req.file_id, "unchanged")
    _step("after_pending_commit")

    # Transaction B.
    await _transaction_b(engine, settings, op_id)
    _step("after_db_commit")
    async with engine.connect() as conn:
        final = (
            await conn.execute(
                text("SELECT status, error_code FROM fs_operations WHERE id = :i"), {"i": op_id}
            )
        ).one()
    return MoveResult(req.file_id, final.status, op_id, final.error_code)


class _FailedWithRecord(Exception):
    def __init__(self, code: str, op_id: int | None) -> None:
        super().__init__(code)
        self.code = code
        self.op_id = op_id


class _NoChange(Exception):
    pass


async def _transaction_a(
    engine: AsyncEngine,
    settings: Any,
    req: MoveRequest,
    src_path: str,
    *,
    requested_by: int,
    job_id: int | None,
) -> tuple[int, str]:
    failure: str | None = None
    file_row: Any = None
    dest = ""
    try:
        async with engine.begin() as conn:
            row = (
                (
                    await conn.execute(
                        text(
                            """SELECT af.id, af.asset_id, af.relative_path, af.file_name, af.folder_id, af.revision,
                                  af.status, af.byte_size, af.mtime_ns, af.source_id, a.content_hash
                           FROM asset_files af JOIN assets a ON a.id = af.asset_id WHERE af.id = :i"""
                        ),
                        {"i": req.file_id},
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise _FailedWithRecord("source_missing", None)
            file_row = row
            src_path = row["relative_path"]
            folder = (
                await conn.execute(
                    text("SELECT relative_path, source_id FROM folders WHERE id = :i"), {"i": req.folder_id}
                )
            ).first()
            new_name = req.new_name if req.new_name is not None else row["file_name"]
            dest = join(folder.relative_path, new_name) if folder is not None else ""
            # Locks first, then every check, so the checks cannot be outrun.
            await _lock_move(conn, src_path, dest or src_path)
            row = (
                (
                    await conn.execute(
                        text(
                            """SELECT af.id, af.asset_id, af.relative_path, af.file_name, af.folder_id, af.revision,
                                  af.status, af.root, af.source_id, a.content_hash
                           FROM asset_files af JOIN assets a ON a.id = af.asset_id WHERE af.id = :i FOR UPDATE OF af"""
                        ),
                        {"i": req.file_id},
                    )
                )
                .mappings()
                .first()
            )
            file_row = row
            if folder is not None and (
                await conn.execute(text("SELECT 1 FROM folders WHERE id = :i"), {"i": req.folder_id})
            ).first() is None:
                folder = None  # the folder was removed while this waited for its lock
            if row is None or row["relative_path"] != src_path:
                failure = "source_changed"
            elif row["revision"] != req.revision:
                failure = "source_changed"
            elif row["root"] != "library":
                failure = "source_changed"  # only files of the library are moved
            elif row["status"] != "present":
                failure = "source_missing"
            elif (
                folder is None
                or folder.source_id != row["source_id"]  # a file moves only within its own source
                or not storable(new_name)
                or extension(new_name) != extension(row["file_name"])
            ):
                failure = "io_error"
            elif dest == src_path:
                raise _NoChange
            else:
                clash = (
                    await conn.execute(
                        text(
                            """SELECT id, status FROM asset_files
                               WHERE path_key = mm_path_key(CAST(:d AS text)) AND id <> :i AND root = 'library'
                                 AND source_id = :s"""
                        ),
                        {"d": dest, "i": req.file_id, "s": row["source_id"]},
                    )
                ).first()
                if clash is not None and clash.status == "present":
                    failure = "destination_exists"
            if failure is None:
                has_sidecar = await asyncio.to_thread(_sidecar_exists, settings, src_path)
                try:
                    async with conn.begin_nested():
                        op_id = (
                            await conn.execute(
                                text(
                                    """INSERT INTO fs_operations (operation, job_id, asset_file_id, source_path,
                                              dest_path, content_hash, has_sidecar, requested_by)
                                       VALUES ('move_file', :j, :f, :s, :d, :h, :x, :u) RETURNING id"""
                                ),
                                {
                                    "j": job_id,
                                    "f": req.file_id,
                                    "s": src_path,
                                    "d": dest,
                                    "h": row["content_hash"],
                                    "x": has_sidecar,
                                    "u": requested_by,
                                },
                            )
                        ).scalar_one()
                except IntegrityError as e:
                    msg = str(e.orig)
                    failure = "destination_exists" if "pending_dest" in msg else "source_changed"
                else:
                    return op_id, dest
    except _NoChange:
        raise
    except _FailedWithRecord:
        raise
    # The transaction ended without an operation: record why.
    assert failure is not None and file_row is not None
    op_id = await _record_failed(
        engine,
        job_id=job_id,
        requested_by=requested_by,
        file_row=file_row,
        source=src_path,
        dest=dest or src_path,
        code=failure,
    )
    raise _FailedWithRecord(failure, op_id)


def _dir_exists(settings: Any, folder_rel: str) -> bool:
    """True if the folder exists on disk as a real directory (the library root is '')."""
    if not folder_rel:
        return os.path.isdir(real_root(settings))
    parent, name = split(folder_rel)
    directory = str(resolve(settings, parent)) if parent else real_root(settings)
    leaf = os.path.join(directory, name)
    return name in fsops.names_in(directory) and os.path.isdir(leaf) and not os.path.islink(leaf)


def _sidecar_exists(settings: Any, rel: str) -> bool:
    try:
        d, n = _dir_and_name(settings, rel)
    except (OSError, PathOutsideLibrary):
        return False
    return (n + ".xmp") in fsops.names_in(d)


async def _transaction_b(engine: AsyncEngine, settings: Any, op_id: int) -> None:
    async with engine.begin() as conn:
        op = (
            (await conn.execute(text("SELECT * FROM fs_operations WHERE id = :i"), {"i": op_id}))
            .mappings()
            .first()
        )
        if op is None or op["status"] != "pending":
            return
        await _lock_move(conn, op["source_path"], op["dest_path"])
        await _finish_operation(conn, settings, op_id, recovering=False)


# ---------------------------------------------------------------- doing the work


@dataclass
class _Probe:
    src_present: bool
    dst_present: bool
    same_file: bool
    src_stat: os.stat_result | None = None


def _probe(settings: Any, src_rel: str, dst_rel: str) -> _Probe:
    sd, sn = _dir_and_name(settings, src_rel)
    dd, dn = _dir_and_name(settings, dst_rel)
    src_present = sn in fsops.names_in(sd)
    dst_present = dn in fsops.names_in(dd)
    same = False
    st = None
    if src_present:
        st = os.stat(os.path.join(sd, sn))
    if src_present and dst_present and st is not None:
        try:
            same = os.path.samestat(st, os.stat(os.path.join(dd, dn)))
        except OSError:
            same = False
    return _Probe(src_present, dst_present, same, st)


async def _fail_operation(conn: AsyncConnection, op_id: int, code: str) -> None:
    await conn.execute(
        text(
            "UPDATE fs_operations SET status = 'failed', error_code = :c, finished_at = now() WHERE id = :i"
        ),
        {"c": code, "i": op_id},
    )
    log.info("operation %s failed: %s", op_id, code)


async def _finish_operation(conn: AsyncConnection, settings: Any, op_id: int, *, recovering: bool) -> None:
    """Run the remaining steps of one pending move (shared by the normal path and recovery)."""
    op = (
        (await conn.execute(text("SELECT * FROM fs_operations WHERE id = :i FOR UPDATE"), {"i": op_id}))
        .mappings()
        .one()
    )
    if op["status"] != "pending":
        return
    try:
        settings = await _view(conn, settings, op["source_id"])  # the disk of the operation's source
    except OSError:
        await _fail_operation(conn, op_id, "io_error")
        return
    src, dst = op["source_path"], op["dest_path"]
    is_undo = op["undoes_id"] is not None
    row = (
        (
            await conn.execute(
                text(
                    """SELECT af.id, af.asset_id, af.folder_id, af.relative_path, af.byte_size, af.mtime_ns,
                              af.status, a.content_hash,
                              (af.path_key = mm_path_key(CAST(:s AS text)) AND af.root = 'library'
                               AND af.source_id = :src) AS at_source
                       FROM asset_files af JOIN assets a ON a.id = af.asset_id WHERE af.id = :i"""
                ),
                {"i": op["asset_file_id"], "s": src, "src": op["source_id"]},
            )
        )
        .mappings()
        .first()
    )
    # The row must still be the file the operation was made for: at the source, with that content.
    if row is None or not row["at_source"] or bytes(row["content_hash"]) != bytes(op["content_hash"]):
        await _fail_operation(conn, op_id, "source_changed")
        return

    # The destination folder must exist in the library and on disk. Checked before anything is
    # touched, so a missing folder never leaves a moved file behind. The folder is never created.
    dst_folder_path, dst_name = split(dst)
    folder = (
        await conn.execute(
            text("SELECT id FROM folders WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text))"),
            {"p": dst_folder_path, "s": op["source_id"]},
        )
    ).first()
    try:
        folder_on_disk = await asyncio.to_thread(_dir_exists, settings, dst_folder_path)
    except (OSError, PathOutsideLibrary):
        await _fail_operation(conn, op_id, "io_error")
        return
    if folder is None or not folder_on_disk:
        await _fail_operation(conn, op_id, "folder_missing" if is_undo else "io_error")
        return

    try:
        probe = await asyncio.to_thread(_probe, settings, src, dst)
    except (OSError, PathOutsideLibrary):
        await _fail_operation(conn, op_id, "io_error")
        return

    action: str
    if probe.src_present and not probe.dst_present:
        # Not moved yet. The source must still be the file we recorded.
        st = probe.src_stat
        if st is None or (st.st_size, st.st_mtime_ns) != (row["byte_size"], row["mtime_ns"]):
            await _fail_operation(conn, op_id, "source_changed")
            return
        action = "rename"
    elif probe.src_present and probe.dst_present:
        if probe.same_file:
            action = (
                "unlink_source"  # two names in the listing, one file: the link was made, the unlink was not
            )
        else:
            await _fail_operation(conn, op_id, "destination_exists")
            return
    elif probe.dst_present:
        try:
            h = await asyncio.to_thread(hash_file, settings, dst, quiet_seconds=0)
        except Exception:
            await _fail_operation(conn, op_id, "source_missing")
            return
        if h.digest != bytes(op["content_hash"]):
            await _fail_operation(conn, op_id, "source_missing")
            return
        action = "done_on_disk"
    else:
        await _fail_operation(conn, op_id, "source_missing")
        return

    try:
        await asyncio.to_thread(_do_disk_steps, settings, src, dst, action, bool(op["has_sidecar"]))
    except FileExistsError:
        await _fail_operation(conn, op_id, "destination_exists")
        return
    except (OSError, PathOutsideLibrary):
        await _fail_operation(conn, op_id, "io_error")
        return

    # Database part, in the same transaction as the status change.
    d_abs = await asyncio.to_thread(_abs_exact, settings, dst)
    st = await asyncio.to_thread(os.stat, d_abs)
    was_hidden = await visibility.is_hidden(conn, row["asset_id"])
    await conn.execute(
        text(
            """DELETE FROM asset_files WHERE path_key = mm_path_key(CAST(:d AS text))
                 AND status = 'missing' AND id <> :i AND root = 'library' AND source_id = :s"""
        ),
        {"d": dst, "i": row["id"], "s": op["source_id"]},
    )
    await conn.execute(
        text(
            """UPDATE asset_files SET folder_id = :f, folder_path = :fp, file_name = :n,
                      byte_size = :s, mtime_ns = :m WHERE id = :i"""
        ),
        {
            "f": folder.id,
            "fp": dst_folder_path,
            "n": dst_name,
            "s": st.st_size,
            "m": st.st_mtime_ns,
            "i": row["id"],
        },
    )
    asset_id = row["asset_id"]
    if split(src)[0] != dst_folder_path:
        for job in ("extract_metadata", "derive_tags"):  # folder dates and the event tag follow the folder
            await conn.execute(
                text("SELECT enqueue_job(:t, :k, CAST(:a AS bigint))"),
                {"t": job, "k": f"asset:{asset_id}", "a": asset_id},
            )
        # A photo that left `[Originals]` is visible now: queue the jobs it missed.
        await visibility.on_files_changed(conn, settings, asset_id, was_hidden)
    await events.notify_assets(conn, [asset_id], ["files"])
    _step("before_db_commit")
    await conn.execute(
        text("UPDATE fs_operations SET status = 'done', finished_at = now() WHERE id = :i"), {"i": op_id}
    )


def _do_disk_steps(settings: Any, src: str, dst: str, action: str, has_sidecar: bool) -> None:
    sd, sn = _dir_and_name(settings, src)
    dd, dn = _dir_and_name(settings, dst)
    s_abs, d_abs = os.path.join(sd, sn), os.path.join(dd, dn)
    if action == "rename":
        _step("before_rename")
        _rename(s_abs, d_abs, sd, sn, dn, same_dir=(sd == dd))
        _step("after_rename")
    elif action == "unlink_source":
        os.unlink(s_abs)
        _step("after_rename")
    if has_sidecar:
        sx, dx = sn + ".xmp", dn + ".xmp"
        if sx in fsops.names_in(sd) and dx not in fsops.names_in(dd):
            try:
                fsops.rename_noreplace(os.path.join(sd, sx), os.path.join(dd, dx))
            except FileExistsError:
                pass  # another sidecar is already there: leave ours where it is
        _step("after_sidecar")
    fsops.sync_dir(dd)
    if sd != dd:
        fsops.sync_dir(sd)
    _step("after_fsync")


def _rename(s_abs: str, d_abs: str, sd: str, sn: str, dn: str, *, same_dir: bool) -> None:
    try:
        fsops.rename_noreplace(s_abs, d_abs, between=lambda: _step("after_link"))
    except FileExistsError:
        # On a case-insensitive filesystem a case-only or Unicode-form-only rename "exists": it is
        # the source itself. A listing tells the two cases apart.
        names = fsops.names_in(sd)
        if same_dir and path_key(sn) == path_key(dn) and sn in names and dn not in names:
            os.rename(s_abs, d_abs)
        else:
            raise


# ---------------------------------------------------------------- recovery


async def recover_operation(engine: AsyncEngine, settings: Any, op_id: int) -> None:
    async with engine.begin() as conn:
        op = (
            (
                await conn.execute(
                    text(
                        "SELECT id, operation, status, source_path, dest_path, dest_root, source_id FROM fs_operations WHERE id = :i"
                    ),
                    {"i": op_id},
                )
            )
            .mappings()
            .first()
        )
        if op is None or op["status"] != "pending":
            return
        if op["dest_root"] == "library" and not settings.library_writable:
            return  # nothing is written into the library until NAS writes are approved
        try:
            await _view(conn, settings, op["source_id"], op["dest_root"])
        except OSError:
            return  # the source folder or the output folder is not known: leave it pending
        await conn.execute(
            text(
                "UPDATE suppression_tokens SET expires_at = now() + interval '10 minutes' WHERE fs_operation_id = :i"
            ),
            {"i": op_id},
        )
        if op["operation"] == "move_file":
            await _lock_move(conn, op["source_path"], op["dest_path"])
            await _finish_operation(conn, settings, op_id, recovering=True)
        elif op["operation"] == "create_file":
            await _lock(conn, op["dest_path"])
            await _recover_create(conn, settings, op_id)
        elif op["operation"] in ("create_folder", "delete_folder"):
            from . import folderops  # imports this module: loaded late

            await folderops.recover_folder_operation(conn, settings, op["operation"], op_id, op["dest_path"])
        else:
            await _fail_operation(conn, op_id, "io_error")


async def recover_pending(engine: AsyncEngine, settings: Any) -> dict[str, int]:
    """At startup: finish or fail every pending operation. Returns counts by outcome.

    Does nothing while the library is read-only or unreachable: the operations stay pending and
    their tokens are extended, so nothing is decided about a share that is not there.
    """
    counts = {"done": 0, "failed": 0, "pending": 0}
    async with engine.connect() as conn:
        found = (
            await conn.execute(
                text("SELECT id, dest_root, source_id FROM fs_operations WHERE status = 'pending' ORDER BY id")
            )
        ).all()
    ids = [r[0] for r in found]
    if not ids:
        return counts
    # A library operation waits while NAS writes are off or its source cannot be read; the other
    # sources and the local output folder are not held back by it.
    reachable: dict[int, bool] = {}
    for sid in {r[2] for r in found if r[1] == "library"}:
        ok = settings.library_writable
        if ok:
            try:
                async with engine.connect() as conn:
                    view = await _view(conn, settings, sid)
                ok = bool(await asyncio.to_thread(lambda v=view: os.listdir(real_root(v))))
            except OSError:
                ok = False
        reachable[sid] = ok
    skip = {r[0] for r in found if r[1] == "library" and not reachable[r[2]]}
    if skip:
        async with engine.begin() as conn:
            await conn.execute(
                text("""UPDATE suppression_tokens SET expires_at = now() + interval '10 minutes'
                        WHERE fs_operation_id = ANY(CAST(:ids AS bigint[]))"""),
                {"ids": sorted(skip)},
            )
    for op_id in ids:
        if op_id in skip:
            continue
        try:
            await recover_operation(engine, settings, op_id)
        except Exception as e:  # keep recovering the others
            log.error("recovery of operation %s raised %s", op_id, type(e).__name__)
    async with engine.connect() as conn:
        for status, n in (
            await conn.execute(
                text(
                    "SELECT status, count(*) FROM fs_operations WHERE id = ANY(CAST(:ids AS bigint[])) GROUP BY 1"
                ),
                {"ids": ids},
            )
        ).all():
            counts[status] = n
    return counts


# ---------------------------------------------------------------- created files (derived photos)


def tmp_name(op_id: int) -> str:
    return f".mm-{op_id}.tmp"


async def _recover_create(conn: AsyncConnection, settings: Any, op_id: int) -> None:
    """A derived file was being created: register it if it is complete, otherwise clean up."""
    op = (
        (await conn.execute(text("SELECT * FROM fs_operations WHERE id = :i FOR UPDATE"), {"i": op_id}))
        .mappings()
        .one()
    )
    dst = op["dest_path"]
    try:
        settings = await _view(conn, settings, op["source_id"], op["dest_root"])  # the root the file is made in
    except OSError:
        await _fail_operation(conn, op_id, "io_error")
        return
    dd, dn = await asyncio.to_thread(_dir_and_name, settings, dst)
    tmp = os.path.join(dd, tmp_name(op_id))
    expected = bytes(op["content_hash"])

    def inspect() -> str:
        names = fsops.names_in(dd)
        if dn in names:
            try:
                h = hash_file(settings, dst, quiet_seconds=0)
            except Exception:
                return "other"
            return "ok" if h.digest == expected else "other"
        return "absent"

    state = await asyncio.to_thread(inspect)
    if await asyncio.to_thread(os.path.lexists, tmp):
        await asyncio.to_thread(os.unlink, tmp)
    if state == "other":
        await _fail_operation(conn, op_id, "destination_exists")
    elif state == "absent":
        await _fail_operation(conn, op_id, "io_error")
    else:
        await _register_created(conn, settings, op)


async def _register_created(conn: AsyncConnection, settings: Any, op: Any) -> None:
    dst = op["dest_path"]
    folder_path, name = split(dst)
    d_abs = await asyncio.to_thread(_abs_exact, settings, dst)
    st = await asyncio.to_thread(os.stat, d_abs)
    folder = (
        await conn.execute(
            text("SELECT id FROM folders WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text))"),
            {"p": folder_path, "s": op["source_id"]},
        )
    ).first()
    if folder is None:
        await _fail_operation(conn, op["id"], "io_error")
        return
    detail = op["detail"] or {}
    asset_id = (
        await conn.execute(
            text("SELECT id FROM assets WHERE content_hash = :h"), {"h": bytes(op["content_hash"])}
        )
    ).scalar()
    if asset_id is None:
        asset_id = (
            await conn.execute(
                text(
                    """INSERT INTO assets (content_hash, byte_size, mime_type, asset_type, derived_from_id, derivation_kind)
                       VALUES (:h, :s, :m, :t, :d, :k) RETURNING id"""
                ),
                {
                    "h": bytes(op["content_hash"]),
                    "s": st.st_size,
                    "m": mime_for(name),
                    "t": asset_type_for(name),
                    "d": detail.get("derived_from_id"),
                    "k": detail.get("derivation_kind"),
                },
            )
        ).scalar_one()
        for job in ("extract_metadata", "make_previews"):
            await conn.execute(
                text("SELECT enqueue_job(:t, :k, CAST(:a AS bigint))"),
                {"t": job, "k": f"asset:{asset_id}", "a": asset_id},
            )
    file_id = (
        await conn.execute(
            text(
                """INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, root, source_id)
                   VALUES (:a, :f, :fp, :n, :s, :m, :r, :src)
                   ON CONFLICT (source_id, root, path_key) DO UPDATE SET asset_id = EXCLUDED.asset_id, byte_size = EXCLUDED.byte_size,
                     mtime_ns = EXCLUDED.mtime_ns, status = 'present', missing_since = NULL
                   RETURNING id"""
            ),
            {
                "a": asset_id,
                "f": folder.id,
                "fp": folder_path,
                "n": name,
                "s": st.st_size,
                "m": st.st_mtime_ns,
                "r": op["dest_root"],
                "src": op["source_id"],
            },
        )
    ).scalar_one()
    await conn.execute(
        text(
            "UPDATE fs_operations SET status = 'done', finished_at = now(), asset_file_id = :f WHERE id = :i"
        ),
        {"f": file_id, "i": op["id"]},
    )
