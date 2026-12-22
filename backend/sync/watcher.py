"""Folder watcher. A hint, never the source of truth: it only asks for scans of affected folders.

One `SourceWatcher` watches one source folder (docs/architecture.md "Sources", "Watcher"). Events
are collected, debounced per folder, filtered against unexpired suppression tokens of that source
(paths the app itself is moving), and turned into `scan_library` jobs with `source_id` and
`folder_path`, under the key `folder:<source id>:<path key>`. The scheduled scan finds whatever the
watcher misses.

`LibraryWatcher` runs the watchers: one for each source in use whose folder is on one of the
server's own disks (a fixed or removable drive; never a network share, which does not report changes
reliably). Network shares are checked only by the weekly scan and "Check for new photos". It starts
and stops watchers as sources are added, removed, re-pointed or rescoped, and tries again every
30 seconds for a source that is not reachable.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from watchdog.events import FileSystemEvent, FileSystemEventHandler

from .library import SourceInfo, SourceView, load_sources, real_root
from .paths import is_ignored_dir_name, is_media_name, split, year_folder

log = logging.getLogger("mm.sync.watcher")

# Linux file systems that are somebody else's disk: no change notifications to rely on.
_NETWORK_FS = frozenset(
    {"nfs", "nfs4", "cifs", "smb3", "smbfs", "afs", "ceph", "glusterfs", "9p", "davfs", "fuse.sshfs",
     "fuse.rclone", "fuse.gvfsd-fuse", "lustre", "ncpfs"}
)  # fmt: skip


def _linux_fs_type(path: str) -> str | None:
    best, fstype = "", None
    try:
        with open("/proc/self/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mount = parts[1].replace("\\040", " ")
                if (path == mount or path.startswith(mount.rstrip("/") + "/")) and len(mount) >= len(best):
                    best, fstype = mount, parts[2]
    except OSError:
        return None
    return fstype


def is_local_disk(path: str) -> bool:
    """True if `path` is on one of this computer's own disks (fixed or removable), not a share.

    Windows: `GetDriveTypeW` of the drive of the resolved path is DRIVE_FIXED or DRIVE_REMOVABLE; a
    `\\\\host\\share` path is never local. Linux: the file system of the mount that holds the path is not a
    network file system. When it cannot be told, the answer is False (not watched, still scanned).
    """
    try:
        real = os.path.realpath(path)
    except OSError:
        return False
    if os.name == "nt":
        import ctypes

        drive = os.path.splitdrive(real)[0]
        if not drive or drive.startswith("\\\\"):
            return False
        kind = ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")  # type: ignore[attr-defined]
        return kind in (2, 3)  # DRIVE_REMOVABLE, DRIVE_FIXED
    if sys.platform.startswith("linux"):
        fstype = _linux_fs_type(real)
        return fstype is not None and fstype not in _NETWORK_FS
    return False


@dataclass
class _Pending:
    last: float
    files: set[str] = field(default_factory=set)  # files that caused it (for suppression)
    directory_event: bool = False  # a folder appeared or moved: never suppressed


class SourceWatcher(FileSystemEventHandler):
    """The watcher of one source folder."""

    def __init__(
        self,
        engine: AsyncEngine,
        settings: Any,
        source: SourceInfo,
        *,
        debounce_seconds: float = 5.0,
        polling: bool = False,
        poll_interval: float = 30.0,
    ) -> None:
        self.engine = engine
        self.settings = settings
        self.source = source
        self.debounce = debounce_seconds
        self.polling = polling  # tests only: a polling observer instead of native events
        self.poll_interval = poll_interval
        self._root = ""
        self._lock = threading.Lock()
        self._pending: dict[str, _Pending] = {}

    # ------------------------------------------------------------ events (any thread)

    def _rel(self, path: str | bytes) -> str | None:
        if isinstance(path, bytes):
            path = os.fsdecode(path)
        root = self._root
        norm = os.path.normcase
        if not root or not norm(path).startswith(norm(root).rstrip("\\/") + os.sep):
            return None
        return path[len(root.rstrip("\\/")) + 1 :].replace(os.sep, "/")

    def _in_scope(self, rel: str) -> bool:
        parts = rel.split("/")
        if self.source.year_folders:
            assert self.source.first_year is not None
            if not year_folder(parts[0], self.source.first_year, None):
                return False
        return not any(is_ignored_dir_name(p) for p in parts[:-1])

    def feed(self, rel: str, *, is_directory: bool, now: float | None = None) -> None:
        """Register a change at `rel`. Safe to call from the observer's thread.

        A file directly in the source folder is not registered: a folder scan cannot ask for "the
        top folder only", and a scan of the whole source is not a hint to start. The next scheduled
        scan finds it.
        """
        if not rel or not self._in_scope(rel):
            return
        now = time.monotonic() if now is None else now
        if is_directory:
            if is_ignored_dir_name(rel.rsplit("/", 1)[-1]):
                return
            folder, files, dir_event = rel, set(), True  # scan the folder that appeared or changed
        else:
            if not is_media_name(rel.rsplit("/", 1)[-1]):
                return
            folder, files, dir_event = split(rel)[0], {rel}, False
            if not folder:
                return
        with self._lock:
            p = self._pending.get(folder)
            if p is None:
                p = self._pending[folder] = _Pending(now)
            p.last = now
            p.files |= files
            p.directory_event = p.directory_event or dir_event

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.event_type in ("opened", "closed", "closed_no_write"):
            return
        paths = [event.src_path]
        dest = getattr(event, "dest_path", None)
        if dest:
            paths.append(dest)
        for i, raw in enumerate(paths):
            rel = self._rel(raw)
            if rel is None:
                continue
            is_dir = event.is_directory
            # A removed or moved-away folder changes its parent.
            if is_dir and (event.event_type == "deleted" or (event.event_type == "moved" and i == 0)):
                parent = split(rel)[0]
                self.feed(parent, is_directory=True) if parent else None
            else:
                self.feed(rel, is_directory=is_dir)

    # ------------------------------------------------------------ flushing (event loop)

    async def flush(self, now: float | None = None) -> list[str]:
        """Enqueue scans for folders that were quiet for the debounce time. Returns their paths."""
        now = time.monotonic() if now is None else now
        with self._lock:
            ready = {f: p for f, p in self._pending.items() if now - p.last >= self.debounce}
            for f in ready:
                del self._pending[f]
        if not ready:
            return []
        suppressed = await self._suppressed({p for v in ready.values() for p in v.files})
        folders = []
        for folder, p in ready.items():
            if not p.directory_event and p.files and all(f in suppressed for f in p.files):
                continue
            folders.append(folder)
        # A parent folder scan covers its subfolders.
        keep = [f for f in folders if not any(o != f and f.startswith(o + "/") for o in folders)]
        if keep:
            async with self.engine.begin() as conn:
                for f in sorted(keep):
                    await conn.execute(
                        text(
                            "SELECT enqueue_job('scan_library', 'folder:' || CAST(:s AS text) || ':' || "
                            "mm_path_key(CAST(:f AS text)), NULL, CAST(:p AS jsonb))"
                        ),
                        {
                            "s": str(self.source.id),
                            "f": f,
                            "p": json.dumps({"source_id": self.source.id, "folder_path": f}),
                        },
                    )
            log.info("source %s: requested scans of %d folders", self.source.id, len(keep))
        return sorted(keep)

    async def _suppressed(self, files: set[str]) -> set[str]:
        if not files:
            return set()
        async with self.engine.connect() as conn:
            rows = (
                (
                    await conn.execute(
                        text(
                            """SELECT f FROM unnest(CAST(:files AS text[])) f
                           WHERE EXISTS (SELECT 1 FROM suppression_tokens t
                                         WHERE t.path_key = mm_path_key(f) AND t.source_id = :s
                                           AND t.expires_at > now())"""
                        ),
                        {"files": sorted(files), "s": self.source.id},
                    )
                )
                .scalars()
                .all()
            )
        return set(rows)

    # ------------------------------------------------------------ running

    def _make_observer(self) -> Any:
        if self.polling:
            from watchdog.observers.polling import PollingObserver

            return PollingObserver(timeout=self.poll_interval)
        from watchdog.observers import Observer

        return Observer()

    def start(self) -> Any:
        """Start watching the source folder; returns the observer. Raises OSError if it cannot be read."""
        if not self.source.path:
            raise OSError("the source has no path")
        self._root = real_root(SourceView(self.settings, Path(self.source.path)))
        observer = self._make_observer()
        observer.schedule(self, self._root, recursive=True)
        observer.start()
        return observer

    async def run(self, stop: asyncio.Event) -> None:
        """Watch this one source until `stop` is set. If it is not reachable, try again every 30 seconds."""
        while not stop.is_set():
            observer = None
            try:
                observer = await asyncio.to_thread(self.start)
                mode = "polling" if self.polling else "native events"
                log.info("watching source %s (%s)", self.source.id, mode)
                while not stop.is_set():
                    if not observer.is_alive():
                        raise OSError("observer stopped")
                    await self.flush()
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=1.0)
                    except TimeoutError:
                        pass
            except OSError as e:
                log.warning("watcher of source %s cannot run now (%s)", self.source.id, type(e).__name__)
            finally:
                await _stop_observer(observer)
            if not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=30)
                except TimeoutError:
                    pass


async def _stop_observer(observer: Any) -> None:
    if observer is None:
        return
    try:
        observer.stop()
        await asyncio.to_thread(observer.join, 5)
    except Exception:
        pass


class LibraryWatcher:
    """Runs a `SourceWatcher` for each source in use that is on a local disk."""

    def __init__(
        self,
        engine: AsyncEngine,
        settings: Any,
        *,
        debounce_seconds: float = 5.0,
        polling: bool | None = None,  # kept for callers from before sources: network shares are not watched
        poll_interval: float = 30.0,
        refresh_seconds: float = 30.0,
        is_local: Callable[[str], bool] = is_local_disk,
    ) -> None:
        self.engine = engine
        self.settings = settings
        self.debounce = debounce_seconds
        self.polling = bool(polling)
        self.poll_interval = poll_interval
        self.refresh_seconds = refresh_seconds
        self.is_local = is_local
        self._wake = asyncio.Event()
        # source id -> (what the watcher was started for, watcher, observer)
        self._active: dict[int, tuple[tuple, SourceWatcher, Any]] = {}

    def refresh(self) -> None:
        """Look at the sources again soon (call after a source was added, changed or removed)."""
        self._wake.set()

    @property
    def watched(self) -> list[int]:
        return sorted(self._active)

    async def _reconcile(self) -> None:
        async with self.engine.connect() as conn:
            sources = await load_sources(conn)  # in use, with a path
        wanted: dict[int, SourceInfo] = {}
        for s in sources:
            if await asyncio.to_thread(self.is_local, s.path or ""):
                wanted[s.id] = s
        for sid in list(self._active):
            key, _w, observer = self._active[sid]
            s = wanted.get(sid)
            alive = observer.is_alive()
            if s is None or key != (s.path, s.scope, s.first_year) or not alive:
                del self._active[sid]
                await _stop_observer(observer)
                log.info("stopped watching source %s", sid)
        for sid, s in wanted.items():
            if sid in self._active:
                continue
            w = SourceWatcher(
                self.engine, self.settings, s,
                debounce_seconds=self.debounce, polling=self.polling, poll_interval=self.poll_interval,
            )  # fmt: skip
            try:
                observer = await asyncio.to_thread(w.start)
            except OSError as e:  # not reachable now; the next round tries again
                log.warning("cannot watch source %s now (%s)", sid, type(e).__name__)
                continue
            self._active[sid] = ((s.path, s.scope, s.first_year), w, observer)
            log.info("watching source %s", sid)

    async def run(self, stop: asyncio.Event) -> None:
        """Watch until `stop` is set."""
        next_round = 0.0
        try:
            while not stop.is_set():
                if self._wake.is_set() or time.monotonic() >= next_round:
                    self._wake.clear()
                    next_round = time.monotonic() + self.refresh_seconds
                    try:
                        await self._reconcile()
                    except Exception as e:  # keep the watchers that run
                        log.warning("watcher round failed (%s)", type(e).__name__)
                for _key, w, _observer in list(self._active.values()):
                    await w.flush()
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1.0)
                except TimeoutError:
                    pass
        finally:
            for _key, _w, observer in list(self._active.values()):
                await _stop_observer(observer)
            self._active.clear()
