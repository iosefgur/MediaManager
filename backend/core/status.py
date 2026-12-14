"""The `Status` object: what works right now."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.core.config import Settings
from backend.core.serialize import iso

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


def _probe(root: Path) -> bool:
    try:
        with os.scandir(root) as entries:
            next(entries, None)
        return True
    except OSError:
        return False


class StatusProvider:
    def __init__(self, engine: AsyncEngine, settings: Settings) -> None:
        self._engine = engine
        self._settings = settings
        self._library: tuple[float, bool] = (0.0, False)

    async def _library_available(self) -> bool:
        checked_at, value = self._library
        if time.monotonic() - checked_at < 10:
            return value
        try:  # a stalled share must not stall the API
            value = await asyncio.wait_for(
                asyncio.to_thread(_probe, self._settings.library_root), timeout=3
            )
        except TimeoutError:
            value = False
        self._library = (time.monotonic(), value)
        return value

    async def get(self) -> dict:
        async with self._engine.connect() as conn:
            row = (await conn.execute(_STATUS_SQL)).mappings().one()
        s = self._settings
        return {
            "worker_online": row["online"],
            "worker_last_seen_at": iso(row["seen"]),
            "library_available": await self._library_available(),
            "library_writable": s.library_writable,
            "map_available": (s.data_dir / s.map_file).is_file(),
            "gemini_enabled": row["gemini"],
            "open_questions": row["questions"],
        }
