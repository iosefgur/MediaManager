"""The NAS job runner: claims jobs, runs handlers, keeps leases alive, stops cleanly."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import logging
import time
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.core.ai_schedule import clean_query_embeddings, queue_cluster_faces
from backend.core.config import Settings
from backend.core.jobs import (
    WRITE_JOB_TYPES,
    Handler,
    JobContext,
    JobError,
    LeaseLost,
    claim_jobs,
    enqueue,
    fail_job,
    limit_claim,
)
from backend.core.videofaces import MAX_LIVE_DETECT_JOBS, clean_stale_frames

log = logging.getLogger(__name__)

HANDLER_MODULES = (
    "backend.core.handlers",
    "backend.sync.handlers",
    "backend.ai.handlers",
    "backend.editor.handlers",
)
LANE_JOB_TYPES = ("make_playback", "sample_video_frames")  # a loop of their own, one at a time; copies first
_CLEANUP_EVERY = 3600.0
_HISTORY_CLEANUP_EVERY = 86400.0
_CLUSTER_CHECK_EVERY = 6 * 3600.0
_CLUSTER_FIRST_CHECK = 300.0
_BORROW_EVERY = 24 * 3600.0  # `borrow_from_photos` for the whole library ("People in videos")


def load_handlers(modules: tuple[str, ...] = HANDLER_MODULES) -> dict[str, Handler]:
    """Merge `HANDLERS` of every module that exists. A module that is not written yet is skipped."""
    merged: dict[str, Handler] = {}
    for name in modules:
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name and name.startswith(exc.name):
                log.info("no job handlers in %s yet", name)
                continue
            raise
        for job_type, handler in module.HANDLERS.items():
            if job_type in merged:
                raise RuntimeError(f"job type {job_type} has two handlers")
            merged[job_type] = handler
    return merged


class JobRunner:
    def __init__(
        self,
        settings: Settings,
        engine: AsyncEngine,
        handlers: dict[str, Handler] | None = None,
        heartbeat_interval: float | None = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.handlers = load_handlers() if handlers is None else handlers
        self.heartbeat_interval = heartbeat_interval  # tests only; default is a third of the lease
        self._wake = asyncio.Event()
        self._stopping = False
        self._running: set[asyncio.Task] = set()
        self._lane_running: set[asyncio.Task] = set()
        self._next_cleanup = 0.0
        self._next_history_cleanup = 0.0
        self._next_cluster_check = time.monotonic() + _CLUSTER_FIRST_CHECK
        self._next_borrow = 0.0  # at start, then every 24 hours

    def on_notify(self, payload: str) -> None:
        if payload == "nas":
            self._wake.set()

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()

    def claimable_types(self) -> list[str]:
        writable = self.settings.library_writable
        return [
            t for t in self.handlers
            if (writable or t not in WRITE_JOB_TYPES) and t not in LANE_JOB_TYPES
        ]

    async def _claim_lane(self, leases: dict[str, int]) -> bool:
        """The lane of its own: playback copies take minutes, so one runs at a time and never uses a
        slot of the main loop (docs/architecture.md, "Playback copies", Run)."""
        types = [t for t in LANE_JOB_TYPES if t in self.handlers]
        if not types or self._lane_running:
            return False
        if "sample_video_frames" in types and await self._frames_waiting():
            types.remove("sample_video_frames")  # frames never pile up on the disk while the worker is off
        rows = await limit_claim(self.engine, await claim_jobs(self.engine, types, 1), 1)
        for row in rows:
            task = asyncio.create_task(self._execute(row, leases.get(row["job_type"], 300)))
            self._lane_running.add(task)
            task.add_done_callback(self._finished)
        return bool(rows)

    async def _frames_waiting(self) -> bool:
        """20 or more `detect_video_faces` jobs are live: the lane takes no more frames (a disk cap)."""
        async with self.engine.connect() as conn:
            live = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM jobs WHERE job_type = 'detect_video_faces'"
                        " AND status IN ('queued', 'running')"
                    )
                )
            ).scalar_one()
        return live >= MAX_LIVE_DETECT_JOBS

    async def run(self) -> None:
        """Run until `stop()`; then give running jobs a moment, and hand back what is left."""
        leases = await self._lease_seconds()
        while not self._stopping:
            # Clear before claiming: a notify that arrives while we claim or clean up is kept, not
            # erased after the claim has already looked at the queue.
            self._wake.clear()
            try:
                claimed = await self._claim_more(leases)
                claimed = await self._claim_lane(leases) or claimed
            except Exception as exc:  # database down: poll again
                log.warning("cannot claim jobs (%s)", type(exc).__name__)
                claimed = False
            await self._maybe_cleanup()
            await self._maybe_queue_clustering()
            await self._maybe_queue_borrow()
            if claimed:
                continue
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.settings.job_poll_seconds)
        await self._drain()

    async def _lease_seconds(self) -> dict[str, int]:
        while True:
            try:
                async with self.engine.connect() as conn:
                    rows = await conn.execute(text("SELECT job_type, lease_seconds FROM job_types"))
                    return {r.job_type: r.lease_seconds for r in rows}
            except Exception as exc:
                log.warning("cannot read job types (%s)", type(exc).__name__)
                await asyncio.sleep(self.settings.job_poll_seconds)
                if self._stopping:
                    return {}

    async def _claim_more(self, leases: dict[str, int]) -> bool:
        free = self.settings.job_concurrency - len(self._running)
        types = self.claimable_types()
        if free <= 0 or not types:
            return False
        rows = await limit_claim(self.engine, await claim_jobs(self.engine, types, free), free)
        for row in rows:
            task = asyncio.create_task(self._execute(row, leases.get(row["job_type"], 60)))
            self._running.add(task)
            task.add_done_callback(self._finished)
        return bool(rows)

    def _finished(self, task: asyncio.Task) -> None:
        self._running.discard(task)
        self._lane_running.discard(task)
        self._wake.set()

    async def _execute(self, row: dict, lease_seconds: int) -> None:
        ctx = JobContext(
            job_id=row["id"],
            job_type=row["job_type"],
            asset_id=row["asset_id"],
            payload=row["payload"] or {},
            settings=self.settings,
            engine=self.engine,
            lease_token=row["lease_token"],
            attempt=row["attempts"],
        )
        work = asyncio.ensure_future(self.handlers[ctx.job_type](ctx))
        lost = asyncio.Event()
        beat = asyncio.create_task(self._beat(ctx, work, lost, lease_seconds))
        try:
            await work
            if not ctx.finished:
                await self._fail(ctx, "handler_error", "the handler did not finish the job", False)
        except LeaseLost:
            log.info("job %s: lease lost", ctx.job_id)
        except JobError as exc:
            log.info("job %s (%s) failed: %s", ctx.job_id, ctx.job_type, exc.code)
            await self._fail(ctx, exc.code, exc.message, exc.retry)
        except asyncio.CancelledError:
            if not lost.is_set():  # shutdown: give the job back without using up an attempt
                await asyncio.shield(self._release(ctx))
            raise
        except Exception as exc:  # the message is left out: it could contain a file name
            log.error("job %s (%s) crashed: %s", ctx.job_id, ctx.job_type, type(exc).__name__)
            await self._fail(ctx, "internal_error", type(exc).__name__, True)
        finally:
            beat.cancel()
            if not work.done():
                work.cancel()

    async def _beat(
        self, ctx: JobContext, work: asyncio.Future, lost: asyncio.Event, lease_seconds: int
    ) -> None:
        interval = self.heartbeat_interval or max(1.0, lease_seconds / 3)
        while True:
            await asyncio.sleep(interval)
            try:
                await ctx.heartbeat()
            except LeaseLost:
                lost.set()
                work.cancel()
                return
            except Exception as exc:  # a short database outage; the next beat may work
                log.warning("heartbeat of job %s failed (%s)", ctx.job_id, type(exc).__name__)

    async def _fail(self, ctx: JobContext, code: str, message: str, retry: bool) -> None:
        try:
            await fail_job(self.engine, ctx.job_id, ctx.lease_token, code, message, retry=retry)
        except Exception as exc:
            log.error("cannot record failure of job %s (%s)", ctx.job_id, type(exc).__name__)

    async def _release(self, ctx: JobContext) -> None:
        try:
            await fail_job(
                self.engine, ctx.job_id, ctx.lease_token, "released", "", retry=True, release=True
            )
        except Exception as exc:
            log.error("cannot release job %s (%s)", ctx.job_id, type(exc).__name__)

    async def _drain(self) -> None:
        tasks = list(self._running | self._lane_running)
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=self.settings.job_stop_grace_seconds)
        for task in pending:
            task.cancel()  # _execute releases the job
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _maybe_cleanup(self) -> None:
        if time.monotonic() < self._next_cleanup:
            return
        self._next_cleanup = time.monotonic() + _CLEANUP_EVERY
        try:
            async with self.engine.begin() as conn:
                await conn.execute(
                    text(
                        "DELETE FROM jobs WHERE (status IN ('done', 'cancelled')"
                        " AND finished_at < now() - interval '7 days')"
                        " OR (status = 'failed' AND finished_at < now() - interval '90 days')"
                    )
                )
                await conn.execute(text("DELETE FROM sessions WHERE expires_at < now()"))
        except Exception as exc:
            log.warning("cleanup failed (%s)", type(exc).__name__)
        await self._maybe_clean_history()

    async def _maybe_queue_clustering(self) -> None:
        """Every 6 hours: group faces again if new undecided faces were stored."""
        if time.monotonic() < self._next_cluster_check or not self.settings.enqueue_ai_jobs:
            return
        self._next_cluster_check = time.monotonic() + _CLUSTER_CHECK_EVERY
        try:
            if await queue_cluster_faces(self.engine):
                log.info("cluster_faces queued")
        except Exception as exc:
            log.warning("grouping check failed (%s)", type(exc).__name__)

    async def _maybe_queue_borrow(self) -> None:
        """At start and every 24 hours: one `borrow_from_photos` job for every video. It catches what
        the triggers do not (files moved, gone or shown, sources removed or back, faces detected again,
        a missed job) and is the backfill of videos that were there before the rule existed."""
        if time.monotonic() < self._next_borrow or "borrow_from_photos" not in self.handlers:
            return
        try:
            async with self.engine.begin() as conn:
                await enqueue(conn, "borrow_from_photos", "library")
            self._next_borrow = time.monotonic() + _BORROW_EVERY
        except Exception as exc:  # database down: try again at the next loop
            log.warning("cannot queue borrow_from_photos (%s)", type(exc).__name__)
            self._next_borrow = time.monotonic() + 60.0

    async def _maybe_clean_history(self) -> None:
        if time.monotonic() < self._next_history_cleanup:
            return
        self._next_history_cleanup = time.monotonic() + _HISTORY_CLEANUP_EVERY
        try:
            await clean_history(self.engine, self.settings.data_dir)
        except Exception as exc:
            log.warning("history cleanup failed (%s)", type(exc).__name__)
            self._next_history_cleanup = time.monotonic() + _CLEANUP_EVERY


async def clean_history(engine: AsyncEngine, data_dir: Path | None = None) -> None:
    """Daily: old file batches, undo journals, and sets and views deleted a month ago, and the frames of
    videos older than 7 days whose faces are not being found."""
    async with engine.begin() as conn:
        # Operations and the undo batches of a deleted batch go with it (cascade), so a batch
        # stays while it, or a batch that undoes it, has a pending operation.
        await conn.execute(
            text(
                "DELETE FROM fs_batches b WHERE b.created_at < now() - interval '90 days'"
                " AND NOT EXISTS (SELECT 1 FROM fs_operations o WHERE o.status = 'pending'"
                "   AND (o.batch_id = b.id OR o.batch_id IN"
                "        (SELECT u.id FROM fs_batches u WHERE u.undoes_id = b.id)))"
            )
        )
        await conn.execute(text("DELETE FROM stream_links WHERE expires_at < now()"))
        await conn.execute(text("DELETE FROM changes WHERE created_at < now() - interval '30 days'"))
        await conn.execute(text("DELETE FROM sets WHERE deleted_at < now() - interval '30 days'"))
        await conn.execute(text("DELETE FROM saved_views WHERE deleted_at < now() - interval '30 days'"))
    await clean_query_embeddings(engine)
    if data_dir is not None:
        async with engine.connect() as conn:
            live = set(
                (
                    await conn.execute(
                        text(
                            "SELECT asset_id FROM jobs WHERE job_type = 'detect_video_faces'"
                            " AND status IN ('queued', 'running')"
                        )
                    )
                ).scalars()
            )
        await asyncio.to_thread(clean_stale_frames, data_dir, live)
