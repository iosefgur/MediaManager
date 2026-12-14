"""Folder watcher. A hint, never the source of truth: it only asks for scans of affected folders.

Events are collected, debounced per folder, filtered against unexpired suppression tokens (paths
the app itself is moving), and turned into `scan_library` jobs with `payload.folder_path`. The
scheduled full scan finds whatever the watcher misses. A new top-level year folder is an event on
the library root itself, so it is picked up the same way.

Use the polling observer for network shares, where change notifications are unreliable.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from watchdog.events import FileSystemEvent, FileSystemEventHandler

from .library import real_root
from .paths import is_ignored_dir_name, is_image_name, split, year_folder

log = logging.getLogger("mm.sync.watcher")


@dataclass
class _Pending:
    last: float
    files: set[str] = field(default_factory=set)  # files that caused it (for suppression)
    directory_event: bool = False  # a folder appeared or moved: never suppressed


class LibraryWatcher(FileSystemEventHandler):
    def __init__(
        self,
        engine: AsyncEngine,
        settings: Any,
        *,
        debounce_seconds: float = 5.0,
        polling: bool | None = None,
        poll_interval: float = 30.0,
    ) -> None:
        self.engine = engine
        self.settings = settings
        self.debounce = debounce_seconds
        self.polling = polling if polling is not None else os.environ.get("MM_WATCH_POLLING", "") == "1"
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
        if not year_folder(parts[0], self.settings.first_year, getattr(self.settings, "last_year", None)):
            return False
        return not any(is_ignored_dir_name(p) for p in parts[:-1])

    def feed(self, rel: str, *, is_directory: bool, now: float | None = None) -> None:
        """Register a change at `rel`. Safe to call from the observer's thread."""
        if not rel or not self._in_scope(rel):
            return
        now = time.monotonic() if now is None else now
        if is_directory:
            if is_ignored_dir_name(rel.rsplit("/", 1)[-1]):
                return
            folder, files, dir_event = rel, set(), True  # scan the folder that appeared or changed
        else:
            if not is_image_name(rel.rsplit("/", 1)[-1]):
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
                            "SELECT enqueue_job('scan_library', 'folder:' || mm_path_key(CAST(:f AS text)), "
                            "NULL, CAST(:p AS jsonb))"
                        ),
                        {"f": f, "p": json.dumps({"folder_path": f})},
                    )
            log.info("requested scans of %d folders", len(keep))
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
                                         WHERE t.path_key = mm_path_key(f) AND t.expires_at > now())"""
                        ),
                        {"files": sorted(files)},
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

    async def run(self, stop: asyncio.Event) -> None:
        """Watch until `stop` is set. If the library is not reachable, try again every 30 seconds."""
        while not stop.is_set():
            observer = None
            try:
                self._root = await asyncio.to_thread(real_root, self.settings)
                observer = self._make_observer()
                observer.schedule(self, self._root, recursive=True)
                observer.start()
                log.info("watching the library (%s)", "polling" if self.polling else "native events")
                while not stop.is_set():
                    if not observer.is_alive():
                        raise OSError("observer stopped")
                    await self.flush()
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=1.0)
                    except TimeoutError:
                        pass
            except OSError as e:
                log.warning("watcher cannot run now (%s)", type(e).__name__)
            finally:
                if observer is not None:
                    try:
                        observer.stop()
                        await asyncio.to_thread(observer.join, 5)
                    except Exception:
                        pass
            if not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=30)
                except TimeoutError:
                    pass
