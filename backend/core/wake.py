"""Wakes long-polling `claimJobs` calls when `enqueue_job` notifies channel `mm_jobs` for `worker`."""

from __future__ import annotations

import asyncio
import contextlib


class Wake:
    def __init__(self) -> None:
        self._waiters: set[asyncio.Event] = set()

    def notify(self, payload: str = "worker") -> None:
        if payload == "worker":
            for event in list(self._waiters):
                event.set()

    async def wait(self, seconds: float) -> None:
        """Returns on a notification or after `seconds`, whichever comes first."""
        event = asyncio.Event()
        self._waiters.add(event)
        try:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(event.wait(), max(seconds, 0))
        finally:
            self._waiters.discard(event)
