# ruff: noqa: E501, S608
"""Library scanner: resumable, idempotent, one bad file never stops it.

A scan reads one source (docs/architecture.md "Sources"): its folder, its scope (`year_folders` or
`everything`), its own folders and files in the database. Nothing of another source is read, marked
missing or matched as a move.

Walk order is a pre-order walk with names sorted by code point. `scan_runs.cursor` is the last
directory whose own files are finished, so every directory whose path (as a tuple of names) is
less than or equal to the cursor is done. A resumed scan skips those.

Phases of one scan run, as used by the job handler and by `scan_library`:

    start()     take the scan lock, create or resume the `scan_runs` row
    walk()      list directories, hash changed files (no database transaction is open while
                hashing), then apply the results in a short transaction per chunk
    finalize()  link `[Originals]` pairs, decide which files are missing, close the run

Nothing is decided "missing" until `finalize`, and `finalize` refuses to mark anything if the
library looks unreachable or too many files would go missing.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from . import events, visibility
from .hashing import FileEmpty, FileUnstable, Hashed, hash_file
from .library import (
    PathOutsideLibrary,
    SourceInfo,
    SourceView,
    is_link_or_reparse,
    load_source,
    real_root,
    resolve,
)
from .paths import (
    asset_type_for,
    is_ignored_dir_name,
    is_media_name,
    join,
    mime_for,
    split,
    storable,
    year_folder,
)

log = logging.getLogger("mm.sync.scan")

SCAN_LOCK_KEY = 0x4D4D5343414E  # session advisory lock: one scan handler at a time

Heartbeat = Callable[[dict | None], Awaitable[None]]


class ScanBusy(Exception):
    """Another scan handler holds the scan lock. Retry later."""


class SourceNotScannable(Exception):
    """The source does not exist or has been removed: there is nothing to scan and no row is made."""


class SourceNotNamed(ValueError):
    """No source was named and there is not exactly one source (`mm_only_source()` is NULL)."""


@dataclass
class ScanOptions:
    chunk_files: int = 200  # files hashed before their results are written
    quiet_seconds: float = 2.0  # a file modified more recently than this may still be copied
    flush_seconds: float = 5.0  # how often an idle walk writes its cursor
    # Test hook: called with the relative path after each directory's own files are done.
    on_directory_done: Callable[[str], Awaitable[None]] | None = None


@dataclass
class Counters:
    seen: int = 0
    added: int = 0
    changed: int = 0
    moved: int = 0
    failed: int = 0
    # Not stored in scan_runs; kept for the summary.
    duplicates: int = 0
    deferred: int = 0
    restored: int = 0
    new_assets: int = 0
    replaced: int = 0


@dataclass
class ScanSummary:
    run_id: int
    status: str
    error: str | None
    files_seen: int
    files_added: int
    files_changed: int
    files_moved: int
    files_missing: int
    files_failed: int
    extra: dict[str, int] = field(default_factory=dict)
    source_id: int = 0


@dataclass
class _Item:
    name: str
    size: int
    mtime_ns: int
    row: Any = None
    hashed: Hashed | None = None
    outcome: str = "ok"  # ok | vanished | unstable | empty | unreadable


def _list_dir(path: str) -> tuple[list[str], list[tuple[str, int, int]], list[str]]:
    """(subdirectory names, [(file name, size, mtime_ns)], names we cannot store), sorted."""
    dirs: list[str] = []
    files: list[tuple[str, int, int]] = []
    bad: list[str] = []
    with os.scandir(path) as it:
        for entry in it:
            name = entry.name
            try:
                if is_link_or_reparse(entry):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if not is_ignored_dir_name(name):
                        (dirs if storable(name) else bad).append(name)
                elif entry.is_file(follow_symlinks=False) and is_media_name(name):
                    if not storable(name):
                        bad.append(name)
                        continue
                    st = entry.stat(follow_symlinks=False)
                    files.append((name, st.st_size, st.st_mtime_ns))
            except OSError:
                continue  # vanished while listing
    dirs.sort()
    files.sort()
    bad.sort()
    return dirs, files, bad


class Scanner:
    def __init__(
        self,
        engine: AsyncEngine,
        settings: Any,
        *,
        options: ScanOptions | None = None,
        heartbeat: Heartbeat | None = None,
    ) -> None:
        self.engine = engine
        self.settings = settings
        self.options = options or ScanOptions()
        self.heartbeat = heartbeat
        self.run_id: int = 0
        self.source: SourceInfo | None = None
        self.source_id: int = 0
        self.view: SourceView | None = None  # settings whose library_root is the source folder
        self.resumed = False  # start() took over a run that was already `running`
        self.scope: str = ""  # relative path; '' is the whole source
        self.allow_mass_missing = False
        self.cursor: tuple[str, ...] | None = None
        self.fail_code: str | None = None
        self.noop = False
        self.c = Counters()
        self._lock_conn: AsyncConnection | None = None
        self._folder_ids: dict[str, int] = {}
        self._root_id: int | None = None
        self._last_flush = time.monotonic()
        self._last_event = 0.0
        self._pending_cursor: str | None = None

    # ---------------------------------------------------------------- start / close

    async def start(
        self,
        *,
        source_id: int | None = None,
        folder_path: str | None = None,
        allow_mass_missing: bool = False,
        started_by: int | None = None,
        resume_only: bool = False,
    ) -> int:
        """Take the scan lock and create the run, or resume the one that is `running`.

        A run that is already `running` is resumed whatever source is asked for (its source is the
        one that is scanned, see `self.source_id`): with the lock held, no handler works on it, so it
        was left by a crash or made by the API for this job. Otherwise a new run is made for
        `source_id`, which must be named unless exactly one source exists. With `resume_only` a
        new run is never made: if nothing is running, `noop` is set.
        """
        lock = await self.engine.connect()
        await lock.execution_options(isolation_level="AUTOCOMMIT")
        got = (await lock.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": SCAN_LOCK_KEY})).scalar()
        if not got:
            await lock.close()
            raise ScanBusy
        self._lock_conn = lock
        try:
            async with self.engine.begin() as conn:
                row = (
                    (
                        await conn.execute(
                            text(
                                """SELECT r.id, r.cursor, r.allow_mass_missing, r.source_id, f.relative_path AS scope
                               FROM scan_runs r LEFT JOIN folders f ON f.id = r.folder_id
                               WHERE r.status = 'running'"""
                            )
                        )
                    )
                    .mappings()
                    .first()
                )
                if row is None and resume_only:
                    self.noop = True
                    return 0
                if row is None:
                    if source_id is None:
                        source_id = (await conn.execute(text("SELECT mm_only_source()"))).scalar()
                        if source_id is None:
                            raise SourceNotNamed("a scan must name its source")
                    source = await load_source(conn, source_id)
                    if source is None or source.removed:
                        raise SourceNotScannable
                    self._set_source(source)
                    folder_id = None
                    if folder_path:
                        if self.view is None:
                            self.noop = True  # no path: nothing to scan a folder of
                            return 0
                        resolve(self.view, folder_path)  # raises if it leaves the source
                        if source.year_folders and not self._in_scope_year(folder_path.split("/", 1)[0]):
                            self.noop = True  # out of scope: not read, nothing decided, no folder row made
                            return 0
                        folder_id = await self._existing_folder_id(conn, folder_path)
                        if folder_id is None and await self._is_dir(folder_path):
                            folder_id = await self._ensure_folder_in(conn, folder_path)
                        if folder_id is None:
                            self.noop = True  # not on disk, not known: nothing to scan
                            return 0
                    self.run_id = (
                        await conn.execute(
                            text(
                                """INSERT INTO scan_runs (source_id, folder_id, allow_mass_missing, started_by)
                                   VALUES (:s, :f, :a, :u) RETURNING id"""
                            ),
                            {"s": source.id, "f": folder_id, "a": allow_mass_missing, "u": started_by},
                        )
                    ).scalar_one()
                    self.scope = folder_path or ""
                    self.allow_mass_missing = allow_mass_missing
                    self.cursor = None
                else:
                    source = await load_source(conn, row["source_id"])
                    assert source is not None  # foreign key
                    self._set_source(source)
                    self.resumed = True
                    self.run_id = row["id"]
                    self.scope = row["scope"] or ""
                    self.allow_mass_missing = bool(row["allow_mass_missing"]) or allow_mass_missing
                    self.cursor = tuple(row["cursor"].split("/")) if row["cursor"] else None
                    if self.allow_mass_missing and not row["allow_mass_missing"]:
                        await conn.execute(
                            text("UPDATE scan_runs SET allow_mass_missing = true WHERE id = :i"),
                            {"i": self.run_id},
                        )
            log.info(
                "scan run %s started or resumed, source=%s scope=%s",
                self.run_id,
                self.source_id,
                "folder" if self.scope else "source",
            )
        except BaseException:
            await self.close()
            raise
        return self.run_id

    def _set_source(self, source: SourceInfo) -> None:
        self.source = source
        self.source_id = source.id
        self.view = SourceView(self.settings, Path(source.path)) if source.path else None
        self._folder_ids = {}
        self._root_id = None

    async def close(self) -> None:
        lock, self._lock_conn = self._lock_conn, None
        if lock is not None:
            try:
                await lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SCAN_LOCK_KEY})
            finally:
                await lock.close()

    # ---------------------------------------------------------------- walking

    def _in_scope_year(self, name: str) -> bool:
        """A top-level folder of a `year_folders` source that is read: a year or a range of years
        (`2002-2003`) whose first year is `first_year` or later (no upper limit)."""
        assert self.source is not None and self.source.first_year is not None
        return year_folder(name, self.source.first_year, None)

    def _abs(self, rel: str) -> str:
        assert self.view is not None
        return real_root(self.view) if not rel else str(resolve(self.view, rel))

    async def _has_present_files(self) -> bool:
        async with self.engine.connect() as conn:
            return bool(
                (
                    await conn.execute(
                        text(
                            """SELECT EXISTS (SELECT 1 FROM asset_files WHERE source_id = :s
                                              AND root = 'library' AND status = 'present')"""
                        ),
                        {"s": self.source_id},
                    )
                ).scalar_one()
            )

    async def walk(self) -> None:
        """Visit every directory in scope. Sets `fail_code` if the source cannot be read."""
        if self.view is None:  # a source with no path
            self.fail_code = "library_unavailable"
            return
        try:
            root = real_root(self.view)
            entries = await asyncio.to_thread(lambda: os.listdir(root))
        except OSError:
            self.fail_code = "library_unavailable"
            return
        # An unmounted share often looks like an empty folder. A new, still empty source is not an
        # outage, so an empty folder fails only where the database says there were photos in it.
        if not entries and await self._has_present_files():
            self.fail_code = "library_unavailable"
            return

        assert self.source is not None
        year_rule = self.source.year_folders
        if self.scope:
            if year_rule and not self._in_scope_year(self.scope.split("/", 1)[0]):
                return
            if not await self._is_dir(self.scope):
                return  # the folder is gone; finalize decides about its files
            await self._walk_dir(self.scope)
        elif year_rule:
            tops: list[str] = []
            for name in sorted(entries):
                if self._in_scope_year(name) and await self._is_dir(name):
                    tops.append(name)
            for top in tops:
                await self._walk_dir(top)
        else:
            await self._walk_dir("")  # the source folder itself, then everything below it
        await self._flush_idle(force=True)

    async def _is_dir(self, rel: str) -> bool:
        def check() -> bool:
            try:
                p = self._abs(rel)
                return os.path.isdir(p) and not os.path.islink(p)
            except (OSError, PathOutsideLibrary):
                return False

        return await asyncio.to_thread(check)

    def _done(self, parts: tuple[str, ...]) -> bool:
        return self.cursor is not None and parts <= self.cursor

    async def _walk_dir(self, rel: str) -> None:
        parts = tuple(rel.split("/")) if rel else ()  # the source folder itself is the empty path
        if self._done(parts) and self.cursor is not None and self.cursor[: len(parts)] != parts:
            return  # the whole subtree is before the cursor
        try:
            dirs, files, bad = await asyncio.to_thread(lambda: _list_dir(self._abs(rel)))
        except FileNotFoundError:
            return
        except (OSError, PathOutsideLibrary):
            await self._issue(rel, "unreadable", "directory")
            self.c.failed += 1
            await self._flush_idle(force=True)
            return

        if not self._done(parts):
            for name in bad:
                await self._issue(join(rel, name), "unsupported_name", None)
                self.c.failed += 1
            await self._process_files(rel, files)
            self._pending_cursor = rel
            await self._flush_idle()
            if self.options.on_directory_done is not None:
                await self.options.on_directory_done(rel)

        seen_keys: dict[str, str] = {}
        for name in dirs:
            child = join(rel, name)
            key = await self._db_key(child)
            if key in seen_keys:
                await self._issue(child, "path_collision", "directory")
                self.c.failed += 1
                continue
            seen_keys[key] = name
            await self._walk_dir(child)

    async def _db_key(self, path: str) -> str:
        async with self.engine.connect() as conn:
            return (await conn.execute(text("SELECT mm_path_key(:p)"), {"p": path})).scalar_one()

    # ---------------------------------------------------------------- files of one directory

    async def _lookup(self, conn: AsyncConnection, rel: str, names: list[str]) -> dict[str, Any]:
        res = await conn.execute(
            text(
                """SELECT n.name AS name,
                          mm_path_key(mm_join_path(CAST(:d AS text), n.name)) AS key,
                          af.id, af.asset_id, af.folder_id, af.file_name, af.byte_size, af.mtime_ns,
                          af.status, af.last_scan_id, a.content_hash
                   FROM unnest(CAST(:names AS text[])) AS n(name)
                   LEFT JOIN asset_files af
                          ON af.path_key = mm_path_key(mm_join_path(CAST(:d AS text), n.name))
                         AND af.root = 'library' AND af.source_id = :s
                   LEFT JOIN assets a ON a.id = af.asset_id"""
            ),
            {"d": rel, "names": names, "s": self.source_id},
        )
        return {r["name"]: r for r in res.mappings()}

    async def _process_files(self, rel: str, files: list[tuple[str, int, int]]) -> None:
        if not files:
            return
        items = [_Item(n, s, m) for n, s, m in files]
        async with self.engine.connect() as conn:
            rows = await self._lookup(conn, rel, [i.name for i in items])

        # Two names that are one path to the database (case or Unicode form): keep the first.
        taken: dict[str, str] = {}
        todo: list[_Item] = []
        touch: list[int] = []
        rename: list[tuple[int, str]] = []
        for it in items:
            row = rows[it.name]
            key = row["key"]
            if key in taken:
                await self._issue(join(rel, it.name), "path_collision", None)
                self.c.failed += 1
                continue
            taken[key] = it.name
            self.c.seen += 1
            it.row = row
            if (
                row["id"] is not None
                and row["status"] == "present"
                and row["byte_size"] == it.size
                and row["mtime_ns"] == it.mtime_ns
            ):
                touch.append(row["id"])
                if row["file_name"] != it.name:
                    rename.append((row["id"], it.name))
            else:
                todo.append(it)

        if rename:
            async with self.engine.begin() as conn:
                for rid, name in rename:
                    await self._try_rename_only(conn, rid, name)
        if any(it.row["id"] is None for it in todo):
            await self._ensure_folder(rel)

        for start in range(0, len(todo), self.options.chunk_files):
            chunk = todo[start : start + self.options.chunk_files]
            for it in chunk:
                await self._hash(rel, it)
            async with self.engine.begin() as conn:
                fresh = await self._lookup(conn, rel, [i.name for i in chunk])
                for it in chunk:
                    await self._apply(conn, rel, it, fresh[it.name], touch)
                await self._flush(conn)
            if self.heartbeat is not None:
                await self.heartbeat({"files_seen": self.c.seen})

        if touch:
            async with self.engine.begin() as conn:
                for i in range(0, len(touch), 5000):
                    await conn.execute(
                        text(
                            """UPDATE asset_files SET last_scan_id = :r
                               WHERE id = ANY(CAST(:ids AS bigint[])) AND last_scan_id IS DISTINCT FROM :r"""
                        ),
                        {"r": self.run_id, "ids": touch[i : i + 5000]},
                    )
                await self._flush(conn)

    async def _try_rename_only(self, conn: AsyncConnection, row_id: int, name: str) -> None:
        """A rename that changes only case or Unicode form keeps the row and updates its name."""
        try:
            async with conn.begin_nested():
                await conn.execute(
                    text("UPDATE asset_files SET file_name = :n WHERE id = :i AND file_name <> :n"),
                    {"n": name, "i": row_id},
                )
        except Exception:
            log.warning("name-only update failed for file %s", row_id)

    async def _hash(self, rel: str, it: _Item) -> None:
        path = join(rel, it.name)
        try:
            it.hashed = await asyncio.to_thread(
                hash_file, self.view, path, quiet_seconds=self.options.quiet_seconds
            )
        except FileNotFoundError:
            it.outcome = "vanished"
        except FileUnstable:
            it.outcome = "unstable"
        except FileEmpty:
            it.outcome = "empty"
        except (OSError, PathOutsideLibrary):
            it.outcome = "unreadable"

    # ---------------------------------------------------------------- one file

    async def _claim(self, conn: AsyncConnection, *paths: str) -> bool:
        """Non-blocking path locks (same keys as lock_paths) and no pending operation on them."""
        for p in sorted(set(paths)):
            r = (
                await conn.execute(
                    text(
                        """SELECT pg_try_advisory_xact_lock(hashtextextended(mm_path_key(CAST(:p AS text)), 0)) AS got,
                                  EXISTS (SELECT 1 FROM fs_operations o WHERE o.status = 'pending'
                                          AND o.source_id = :s
                                          AND ((o.dest_root = 'library' AND o.dest_path_key = mm_path_key(CAST(:p AS text)))
                                               OR (o.source_root = 'library' AND o.source_path_key = mm_path_key(CAST(:p AS text))))) AS busy"""
                    ),
                    {"p": p, "s": self.source_id},
                )
            ).one()
            if not r.got or r.busy:
                return False
        return True

    async def _apply(self, conn: AsyncConnection, rel: str, it: _Item, row: Any, touch: list[int]) -> None:
        path = join(rel, it.name)
        known_id = row["id"]

        if it.outcome != "ok" or it.hashed is None:
            if known_id is not None:
                touch.append(known_id)  # the file is there, just not readable now: not missing
            if it.outcome == "unstable":
                self.c.deferred += 1
            elif it.outcome == "empty":
                await self._issue(path, "empty", None)
                self.c.failed += 1
            elif it.outcome == "unreadable":
                await self._issue(path, "unreadable", "file")
                self.c.failed += 1
            return  # vanished: nothing to record

        try:
            async with conn.begin_nested():
                if not await self._claim(conn, path):
                    if known_id is not None:
                        touch.append(known_id)
                    self.c.deferred += 1
                    return
                await self._reconcile(conn, rel, it, row)
        except IntegrityError:
            log.warning("file skipped after a database conflict")
            await self._issue(path, "path_collision", None)
            self.c.failed += 1
        except Exception as e:  # one bad file must not stop the scan
            log.warning("file skipped after an error (%s)", type(e).__name__)
            await self._issue(path, "unreadable", "internal")
            self.c.failed += 1

    async def _reconcile(self, conn: AsyncConnection, rel: str, it: _Item, row: Any) -> None:
        h = it.hashed
        assert h is not None
        path = join(rel, it.name)
        folder_id = self._folder_ids.get(rel)
        asset_id = (
            await conn.execute(text("SELECT id FROM assets WHERE content_hash = :h"), {"h": h.digest})
        ).scalar()

        if row["id"] is not None:
            await self._known_path(conn, it, row, asset_id)
            return

        if folder_id is None:
            folder_id = await self._ensure_folder_in(conn, rel, cache=False)
        if asset_id is None:
            asset_id = await self._new_asset(conn, h, it.name, replaces_id=None)
            await self._insert_file(conn, asset_id, folder_id, rel, it, h)
            self.c.added += 1
            return

        # A photo that was hidden (all files in `[Originals]`) may become visible by this file.
        was_hidden = await visibility.is_hidden(conn, asset_id)
        gone = await self._find_gone_copy(conn, asset_id, path, it.name)
        if gone is not None:
            changed_folder = gone["folder_id"] != folder_id
            await conn.execute(
                text(
                    """UPDATE asset_files SET folder_id = :f, folder_path = :fp, file_name = :n,
                              byte_size = :s, mtime_ns = :m, status = 'present', missing_since = NULL,
                              last_scan_id = :r
                       WHERE id = :i"""
                ),
                {
                    "f": folder_id,
                    "fp": rel,
                    "n": it.name,
                    "s": h.size,
                    "m": h.mtime_ns,
                    "r": self.run_id,
                    "i": gone["id"],
                },
            )
            self.c.moved += 1
            if changed_folder:
                await self._enqueue(conn, "extract_metadata", asset_id)
                await self._enqueue(conn, "derive_tags", asset_id)  # the event comes from the folder
                await visibility.on_files_changed(conn, self.settings, asset_id, was_hidden)
            return

        await self._insert_file(conn, asset_id, folder_id, rel, it, h)
        self.c.added += 1
        self.c.duplicates += 1
        await self._enqueue(conn, "derive_tags", asset_id)  # a copy in another folder may add an event
        await visibility.on_files_changed(conn, self.settings, asset_id, was_hidden)

    async def _known_path(self, conn: AsyncConnection, it: _Item, row: Any, asset_id: int | None) -> None:
        h = it.hashed
        assert h is not None
        if row["asset_id"] is not None and asset_id == row["asset_id"]:
            if row["status"] == "missing":
                self.c.restored += 1
            await self._update_row(conn, row["id"], row["asset_id"], it.name, h)
            return
        # New content at a known path.
        self.c.changed += 1
        if asset_id is None:
            asset_id = await self._new_asset(conn, h, it.name, replaces_id=row["asset_id"])
            self.c.replaced += 1
        await self._update_row(conn, row["id"], asset_id, it.name, h)

    async def _update_row(
        self, conn: AsyncConnection, row_id: int, asset_id: int, name: str, h: Hashed
    ) -> None:
        await conn.execute(
            text(
                """UPDATE asset_files SET asset_id = :a, file_name = :n, byte_size = :s, mtime_ns = :m,
                          status = 'present', missing_since = NULL, last_scan_id = :r
                   WHERE id = :i"""
            ),
            {"a": asset_id, "n": name, "s": h.size, "m": h.mtime_ns, "r": self.run_id, "i": row_id},
        )

    async def _new_asset(self, conn: AsyncConnection, h: Hashed, name: str, replaces_id: int | None) -> int:
        new_id = (
            await conn.execute(
                text(
                    """INSERT INTO assets (content_hash, byte_size, mime_type, asset_type, replaces_id)
                       VALUES (:h, :s, :m, :t, :r) RETURNING id"""
                ),
                {"h": h.digest, "s": h.size, "m": mime_for(name), "t": asset_type_for(name), "r": replaces_id},
            )
        ).scalar_one()
        if replaces_id is not None:
            await conn.execute(
                text("SELECT carry_forward_user_data(:o, :n)"), {"o": replaces_id, "n": new_id}
            )
        await self._record_photo(conn, new_id, "added" if replaces_id is None else "changed")
        await self._enqueue(conn, "extract_metadata", new_id)
        await self._enqueue(conn, "make_previews", new_id)
        self.c.new_assets += 1
        return new_id

    async def _record_photo(self, conn: AsyncConnection, asset_id: int, kind: str) -> None:
        """Note the photo this scan created (docs/architecture.md, "Scans: schedule and report").

        Same transaction as the asset, so a crash records both or neither; a resumed scan finds the
        file known and creates nothing again. Only a scan that is still running and records photos
        (not one that started before migration 0015) may write; otherwise nothing is recorded and
        the file is still imported.
        """
        await conn.execute(
            text(
                """INSERT INTO scan_assets (scan_run_id, asset_id, kind)
                   SELECT r.id, :a, :k FROM scan_runs r
                   WHERE r.id = :r AND r.status = 'running' AND r.photos_recorded
                   ON CONFLICT DO NOTHING"""
            ),
            {"r": self.run_id, "a": asset_id, "k": kind},
        )

    async def _enqueue(self, conn: AsyncConnection, job_type: str, asset_id: int) -> None:
        await conn.execute(
            text("SELECT enqueue_job(:t, :k, CAST(:a AS bigint))"),
            {"t": job_type, "k": f"asset:{asset_id}", "a": asset_id},
        )

    async def _insert_file(
        self, conn: AsyncConnection, asset_id: int, folder_id: int, rel: str, it: _Item, h: Hashed
    ) -> None:
        await conn.execute(
            text(
                """INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size,
                                            mtime_ns, last_scan_id, source_id)
                   VALUES (:a, :f, :fp, :n, :s, :m, :r, :src)"""
            ),
            {
                "src": self.source_id,
                "a": asset_id,
                "f": folder_id,
                "fp": rel,
                "n": it.name,
                "s": h.size,
                "m": h.mtime_ns,
                "r": self.run_id,
            },
        )

    async def _find_gone_copy(self, conn: AsyncConnection, asset_id: int, new_path: str, name: str) -> Any:
        """A file of this asset that was not seen in this run and no longer exists on disk."""
        res = await conn.execute(
            text(
                """SELECT af.id, af.folder_id, af.file_name, af.relative_path
                   FROM asset_files af
                   WHERE af.asset_id = :a AND af.root = 'library' AND af.source_id = :src
                     AND af.last_scan_id IS DISTINCT FROM :r
                     AND NOT EXISTS (SELECT 1 FROM fs_operations o
                                     WHERE o.status = 'pending' AND o.asset_file_id = af.id)
                   ORDER BY (mm_path_key(af.file_name) = mm_path_key(CAST(:n AS text))) DESC,
                            (af.status = 'missing') DESC, af.id"""
            ),
            {"a": asset_id, "r": self.run_id, "n": name, "src": self.source_id},
        )
        for cand in res.mappings().all():
            if await asyncio.to_thread(self._lexists, cand["relative_path"]):
                continue
            if not await self._claim(conn, cand["relative_path"]):
                continue
            return cand
        return None

    def _lexists(self, rel: str) -> bool:
        try:
            return os.path.lexists(self._abs(rel))
        except (OSError, PathOutsideLibrary):
            return True  # cannot tell: do not treat it as gone

    # ---------------------------------------------------------------- folders

    async def _root_folder_id(self, conn: AsyncConnection) -> int:
        if self._root_id is None:
            self._root_id = (
                await conn.execute(
                    text("SELECT id FROM folders WHERE parent_id IS NULL AND source_id = :s"),
                    {"s": self.source_id},
                )
            ).scalar_one()
        return self._root_id

    async def _existing_folder_id(self, conn: AsyncConnection, rel: str) -> int | None:
        return (
            await conn.execute(
                text(
                    "SELECT id FROM folders WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text))"
                ),
                {"p": rel, "s": self.source_id},
            )
        ).scalar()

    async def _ensure_folder(self, rel: str) -> int:
        """Folder row for `rel` (and its parents), committed immediately and cached."""
        if rel in self._folder_ids:
            return self._folder_ids[rel]
        async with self.engine.begin() as conn:
            return await self._ensure_folder_in(conn, rel)

    async def _ensure_folder_in(self, conn: AsyncConnection, rel: str, *, cache: bool = True) -> int:
        if not rel:
            return await self._root_folder_id(conn)
        if rel in self._folder_ids:
            return self._folder_ids[rel]
        parent_rel, name = split(rel)
        parent_id = (
            await self._root_folder_id(conn)
            if not parent_rel
            else await self._ensure_folder_in(conn, parent_rel, cache=cache)
        )
        row = (
            await conn.execute(
                text(
                    "SELECT id, name FROM folders WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text))"
                ),
                {"p": rel, "s": self.source_id},
            )
        ).first()
        if row is None:
            fid = (
                await conn.execute(
                    text(
                        """INSERT INTO folders (source_id, parent_id, parent_path, name) VALUES (:s, :pi, :pp, :n)
                           ON CONFLICT (source_id, path_key) DO NOTHING RETURNING id"""
                    ),
                    {"s": self.source_id, "pi": parent_id, "pp": parent_rel, "n": name},
                )
            ).scalar()
            if fid is None:  # created by someone else just now
                fid = (
                    await conn.execute(
                        text(
                            "SELECT id FROM folders WHERE source_id = :s AND path_key = mm_path_key(CAST(:p AS text))"
                        ),
                        {"p": rel, "s": self.source_id},
                    )
                ).scalar_one()
        else:
            fid = row.id
            if row.name != name:  # renamed outside the app in case or Unicode form only
                await conn.execute(text("UPDATE folders SET name = :n WHERE id = :i"), {"n": name, "i": fid})
        if cache:
            self._folder_ids[rel] = fid
        return fid

    # ---------------------------------------------------------------- bookkeeping

    async def _issue(self, path: str, code: str, detail: str | None) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(
                text(
                    """INSERT INTO scan_issues (scan_run_id, relative_path, code, detail)
                       SELECT :r, :p, :c, :d
                       WHERE NOT EXISTS (SELECT 1 FROM scan_issues WHERE scan_run_id = :r
                                         AND relative_path = :p AND code = :c)"""
                ),
                {"r": self.run_id, "p": path, "c": code, "d": detail},
            )

    async def _flush(self, conn: AsyncConnection, *, cursor: str | None = None) -> None:
        """Write counters (and the cursor, when given) in the transaction that holds the work."""
        c = self.c
        cur = cursor if cursor is not None else self._pending_cursor
        await conn.execute(
            text(
                """UPDATE scan_runs SET files_seen = files_seen + :s, files_added = files_added + :a,
                          files_changed = files_changed + :c, files_moved = files_moved + :m,
                          files_failed = files_failed + :f, cursor = coalesce(:cur, cursor)
                   WHERE id = :i"""
            ),
            {
                "s": c.seen,
                "a": c.added,
                "c": c.changed,
                "m": c.moved,
                "f": c.failed,
                "cur": cur,
                "i": self.run_id,
            },
        )
        c.seen = c.added = c.changed = c.moved = c.failed = 0
        self._last_flush = time.monotonic()
        if time.monotonic() - self._last_event >= 1.0:
            self._last_event = time.monotonic()
            await events.notify_scan(conn, self.run_id)

    async def _flush_idle(self, *, force: bool = False) -> None:
        """Persist the cursor after a directory. Cheap: skipped unless something is due."""
        c = self.c
        due = force or time.monotonic() - self._last_flush >= self.options.flush_seconds
        if due or c.seen or c.failed:
            async with self.engine.begin() as conn:
                await self._flush(conn)
            if self.heartbeat is not None:
                await self.heartbeat(None)

    # ---------------------------------------------------------------- finishing

    async def finalize(self, conn: AsyncConnection) -> ScanSummary:
        """Link `[Originals]` pairs, decide which files are missing, and close the run."""
        # Counters and cursor first, in this transaction.
        await self._flush(conn)
        if self.fail_code is None:
            await self._link_earlier_edit_pairs(conn)
            self.fail_code = await self._mark_missing(conn)
        status = "failed" if self.fail_code else "completed"
        await conn.execute(
            text(
                """UPDATE scan_runs SET status = :s, error = :e, finished_at = now()
                   WHERE id = :i AND status = 'running'"""
            ),
            {"s": status, "e": self.fail_code, "i": self.run_id},
        )
        await events.notify_scan(conn, self.run_id)
        await events.notify(conn, "resync", {"reason": "scan"})
        s = (
            await conn.execute(
                text(
                    """SELECT files_seen, files_added, files_changed, files_moved, files_missing, files_failed
                       FROM scan_runs WHERE id = :i"""
                ),
                {"i": self.run_id},
            )
        ).one()
        return ScanSummary(
            run_id=self.run_id,
            status=status,
            error=self.fail_code,
            files_seen=s.files_seen,
            files_added=s.files_added,
            files_changed=s.files_changed,
            files_moved=s.files_moved,
            files_missing=s.files_missing,
            files_failed=s.files_failed,
            extra={
                "duplicates": self.c.duplicates,
                "deferred": self.c.deferred,
                "restored": self.c.restored,
                "new_assets": self.c.new_assets,
                "replaced": self.c.replaced,
            },
            source_id=self.source_id,
        )

    def _scope_sql(self) -> tuple[str, dict[str, Any]]:
        """Which files of this source the scan decides about (the scan's own scope, never another
        source's files). Files in a folder out of the source's scope (`folders.in_scope`, kept by the
        database from the source's scope) are never decided about: the scan did not read them, and
        they are hidden, not missing (docs/architecture.md "Sources", Scope)."""
        assert self.source is not None
        base = (
            "af.source_id = :src AND af.folder_id NOT IN (SELECT id FROM folders WHERE NOT in_scope) AND "
        )
        if self.scope:
            return (
                base
                + "(af.relative_path = CAST(:scope AS text) OR left(af.relative_path, length(CAST(:scope AS text)) + 1) = CAST(:scope AS text) || '/')",
                {"scope": self.scope, "src": self.source_id},
            )
        return base + "true", {"src": self.source_id}

    async def _mark_missing(self, conn: AsyncConnection) -> str | None:
        scope_sql, params = self._scope_sql()
        unreadable = (
            (
                await conn.execute(
                    text(
                        """SELECT relative_path FROM scan_issues
                       WHERE scan_run_id = :r AND code = 'unreadable' AND detail = 'directory'"""
                    ),
                    {"r": self.run_id},
                )
            )
            .scalars()
            .all()
        )
        where = f"""af.root = 'library' AND af.status = 'present' AND af.last_scan_id IS DISTINCT FROM :r AND {scope_sql}
              AND NOT EXISTS (SELECT 1 FROM unnest(CAST(:skip AS text[])) p
                              WHERE af.relative_path = p OR left(af.relative_path, length(p) + 1) = p || '/')
              AND NOT EXISTS (SELECT 1 FROM fs_operations o WHERE o.status = 'pending' AND o.asset_file_id = af.id)"""
        params = {**params, "r": self.run_id, "skip": list(unreadable)}
        count = (
            await conn.execute(text(f"SELECT count(*) FROM asset_files af WHERE {where}"), params)
        ).scalar_one()
        total_seen = (
            await conn.execute(text("SELECT files_seen FROM scan_runs WHERE id = :i"), {"i": self.run_id})
        ).scalar_one()
        if count and not self.allow_mass_missing:
            if total_seen == 0 and not self.scope:
                return "library_unavailable"
            if count > self.settings.scan_max_missing:
                return "too_many_missing"
        if count:
            await conn.execute(
                text(
                    f"""UPDATE asset_files af SET status = 'missing', missing_since = now()
                        WHERE {where}"""
                ),
                params,
            )
            await conn.execute(
                text("UPDATE scan_runs SET files_missing = files_missing + :n WHERE id = :i"),
                {"n": count, "i": self.run_id},
            )
        return None

    async def _link_earlier_edit_pairs(self, conn: AsyncConnection) -> None:
        scope = (
            "AND e.source_id = :src AND o.source_id = :src "
            "AND e.folder_id NOT IN (SELECT id FROM folders WHERE NOT in_scope)"
        )
        params: dict[str, Any] = {"src": self.source_id}
        if self.scope:
            scope += (
                " AND (e.relative_path = CAST(:scope AS text) OR left(e.relative_path, "
                "length(CAST(:scope AS text)) + 1) = CAST(:scope AS text) || '/')"
            )
            params["scope"] = self.scope
        pairs = (
            await conn.execute(
                text(
                    f"""SELECT DISTINCT ON (e.asset_id) e.asset_id AS edit_id, o.asset_id AS orig_id
                        FROM asset_files o
                        JOIN folders fo ON fo.id = o.folder_id AND fo.is_originals
                        JOIN asset_files e ON e.folder_id = fo.parent_id
                             AND e.path_key = mm_path_key(mm_join_path(fo.parent_path, o.file_name))
                        JOIN assets a ON a.id = e.asset_id
                        WHERE o.status = 'present' AND e.status = 'present'
                          AND o.root = 'library' AND e.root = 'library'
                          AND e.asset_id <> o.asset_id AND a.derived_from_id IS NULL {scope}
                        ORDER BY e.asset_id, o.asset_id"""
                ),
                params,
            )
        ).all()
        for p in pairs:
            try:
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            """UPDATE assets SET derived_from_id = :o, derivation_kind = 'earlier_edit',
                                      replaces_id = CASE WHEN replaces_id = :o THEN NULL ELSE replaces_id END
                               WHERE id = :e AND derived_from_id IS NULL AND id <> :o"""
                        ),
                        {"o": p.orig_id, "e": p.edit_id},
                    )
            except Exception:
                log.warning("earlier-edit pair for asset %s not linked", p.edit_id)


async def scan_library(
    engine: AsyncEngine,
    settings: Any,
    *,
    source_id: int | None = None,
    folder_path: str | None = None,
    allow_mass_missing: bool = False,
    started_by: int | None = None,
    options: ScanOptions | None = None,
    heartbeat: Heartbeat | None = None,
) -> ScanSummary:
    """Run (or resume) one scan of one source from start to finish in its own transactions.

    `source_id` may be left out only while exactly one source exists (`mm_only_source()`).
    """
    scanner = Scanner(engine, settings, options=options, heartbeat=heartbeat)
    await scanner.start(
        source_id=source_id,
        folder_path=folder_path,
        allow_mass_missing=allow_mass_missing,
        started_by=started_by,
    )
    if scanner.noop:
        await scanner.close()
        return ScanSummary(0, "completed", None, 0, 0, 0, 0, 0, 0)
    try:
        await scanner.walk()
        async with engine.begin() as conn:
            return await scanner.finalize(conn)
    finally:
        await scanner.close()
