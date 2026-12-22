"""The `Status` object: what works right now."""

from __future__ import annotations

import asyncio
import contextlib
import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.core.config import Settings
from backend.core.serialize import iso
from backend.core.sources import probe_limited
from backend.core.video import check_tools

log = logging.getLogger(__name__)

_STATUS_SQL = text(
    """
    SELECT
      (SELECT max(last_seen_at) FROM workers WHERE revoked_at IS NULL) AS seen,
      coalesce((SELECT max(last_seen_at) FROM workers WHERE revoked_at IS NULL)
               > now() - interval '60 seconds', false) AS online,
      (SELECT gemini_enabled FROM app_settings) AS gemini,
      (SELECT count(*) FROM ai_questions WHERE origin = 'ai' AND status = 'open') AS questions
    """
)


class StatusProvider:
    """`Status`. Each source in use is probed in the background (`probe_loop`, every 60 s, at most
    one probe per source at a time, 3 s each); a source seen for the first time is probed on the
    spot, so a new source is never reported from a guess."""

    PROBE_EVERY = 60.0

    def __init__(self, engine: AsyncEngine, settings: Settings) -> None:
        self._engine = engine
        self._settings = settings
        self._available: dict[int, bool] = {}
        self._probing: dict[int, asyncio.Task] = {}
        self.video_tools_available = False  # found by `check_video_tools` at start

    async def _in_use(self) -> list[tuple[int, str | None]]:
        async with self._engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT id, path FROM sources WHERE removed_at IS NULL ORDER BY id")
            )
            return [(r.id, r.path) for r in rows]

    async def _probe_one(self, source_id: int, path: str | None) -> None:
        self._available[source_id] = await probe_limited(path)

    async def check_video_tools(self) -> bool:
        """Run ffmpeg and ffprobe with `-version` (5 s each); the answer holds until the next start."""
        self.video_tools_available = await check_tools(self._settings)
        return self.video_tools_available

    def is_available(self, source_id: int) -> bool:
        return self._available.get(source_id, False)

    def invalidate(self, source_id: int) -> None:
        """The path of a source changed: probe it again at the next `get`."""
        self._available.pop(source_id, None)

    async def refresh(self, only_new: bool = False) -> None:
        """Probe the sources (all, or those not probed yet); one probe per source at a time."""
        sources = await self._in_use()
        for sid in list(self._available):
            if sid not in {s for s, _ in sources}:
                del self._available[sid]
        todo = []
        for sid, path in sources:
            if only_new and sid in self._available:
                continue
            task = self._probing.get(sid)
            if task is None or task.done():
                task = self._probing[sid] = asyncio.ensure_future(self._probe_one(sid, path))
            todo.append(task)
        if todo:
            await asyncio.gather(*todo, return_exceptions=True)

    async def probe_loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.refresh()
            except Exception as exc:
                log.warning("source probe failed (%s)", type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), self.PROBE_EVERY)

    async def get(self) -> dict:
        async with self._engine.connect() as conn:
            row = (await conn.execute(_STATUS_SQL)).mappings().one()
        s = self._settings
        await self.refresh(only_new=True)
        sources = await self._in_use()
        down = [sid for sid, path in sources if not path or not self._available.get(sid, False)]
        return {
            "worker_online": row["online"],
            "worker_last_seen_at": iso(row["seen"]),
            "library_available": not down,
            "unavailable_source_ids": down,
            "library_writable": s.library_writable,
            "map_available": (s.data_dir / s.map_file).is_file(),
            "video_tools_available": self.video_tools_available,
            "gemini_enabled": row["gemini"],
            "open_questions": row["questions"],
        }
