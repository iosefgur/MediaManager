"""The FastAPI application and its background tasks."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.api import (
    accounts,
    assets,
    changes,
    files,
    people,
    search,
    sets,
    sources,
    stream,
    system,
    tags,
    workers,
)
from backend.api.errors import install_error_handlers
from backend.api.limits import BodyLimit
from backend.core.config import Settings
from backend.core.db import listen, make_engine
from backend.core.events import Hub, publish
from backend.core.runner import JobRunner
from backend.core.scans import queue_scheduled_scan
from backend.core.sources import seed_first_source
from backend.core.status import StatusProvider
from backend.core.wake import Wake

log = logging.getLogger(__name__)
PREFIX = "/api/v1"
_STATUS_EVERY = 30.0
_SCAN_FIRST_CHECK = 120.0
_SCAN_CHECK_EVERY = 3600.0


async def _status_monitor(app: FastAPI, stop: asyncio.Event) -> None:
    """Sends `status.changed` when the library appears or disappears, or the worker comes or goes."""
    last: dict | None = None
    while not stop.is_set():
        try:
            current = await app.state.status.get()
            if last is not None and current != last:
                async with app.state.engine.begin() as conn:
                    await publish(conn, "status.changed", current)
            last = current
        except Exception as exc:
            log.warning("status check failed (%s)", type(exc).__name__)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), _STATUS_EVERY)


async def _queue_videos(engine, video_faces: bool = False) -> None:
    """Videos missing metadata or a poster frame (the tools were not there before) get their jobs."""
    from backend.core.requeue import requeue_videos

    try:
        counts = await requeue_videos(engine, video_faces=video_faces)
        if any(counts.values()):
            log.info("videos queued: %s", counts)
    except Exception as exc:
        log.warning("videos not queued (%s)", type(exc).__name__)


async def _scan_schedule(app: FastAPI, stop: asyncio.Event) -> None:
    """Checks 2 minutes after start, then hourly; queues the weekly scan when it is due."""
    delay = _SCAN_FIRST_CHECK
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), delay)
        if stop.is_set():
            return
        delay = _SCAN_CHECK_EVERY
        try:
            async with app.state.engine.begin() as conn:
                await queue_scheduled_scan(conn, app.state.settings.scan_interval_days)
        except Exception as exc:
            log.warning("scheduled scan not queued (%s)", type(exc).__name__)


def create_app(settings: Settings, *, run_background: bool = True) -> FastAPI:
    """`run_background=False` serves requests only (no job runner, no scan schedule)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = make_engine(settings)
        app.state.engine = engine
        app.state.settings = settings
        app.state.status = StatusProvider(engine, settings)
        app.state.offers = {}  # worker id -> job type -> when it was last offered (claimJobs)
        hub = app.state.hub = Hub(engine)
        stop = asyncio.Event()
        try:  # the first source takes MM_LIBRARY_ROOT once, before recovery and any scan
            await seed_first_source(engine, settings)
        except Exception as exc:
            log.error("the first source was not set up (%s)", type(exc).__name__)
        try:  # ffmpeg and ffprobe run with -version; the answer holds until the next start
            tools = await app.state.status.check_video_tools()
        except Exception as exc:
            tools = False
            log.warning("video tools not checked (%s)", type(exc).__name__)
        if not tools:
            log.warning("ffmpeg or ffprobe does not work: videos get no poster frames until it does")
        runner = JobRunner(settings, engine) if run_background else None
        wake = app.state.wake = Wake()

        def on_jobs(payload: str) -> None:
            wake.notify(payload)
            if runner:
                runner.on_notify(payload)

        handlers = {"mm_events": hub.on_notify, "mm_jobs": on_jobs}
        if runner:  # unfinished file operations are settled before any job is claimed
            try:
                from backend.sync.moves import recover_pending

                await recover_pending(engine, settings)
            except Exception as exc:
                log.error("recovery of file operations failed (%s)", type(exc).__name__)
        tasks = [
            asyncio.create_task(listen(settings.database_url, handlers, stop)),
            asyncio.create_task(hub.run(stop)),
            asyncio.create_task(_status_monitor(app, stop)),
            asyncio.create_task(app.state.status.probe_loop(stop)),
        ]
        if runner:
            tasks.append(asyncio.create_task(runner.run()))
            if tools:
                tasks.append(asyncio.create_task(_queue_videos(engine, settings.video_faces == "on")))
            if settings.watch_enabled:
                from backend.sync.watcher import LibraryWatcher

                watcher = LibraryWatcher(engine, settings, polling=settings.watch_polling)
                app.state.watcher = watcher  # told when a source changes (api/sources.py)
                tasks.append(asyncio.create_task(watcher.run(stop)))
            if settings.scan_schedule_enabled:
                tasks.append(asyncio.create_task(_scan_schedule(app, stop)))
        try:
            yield
        finally:
            stop.set()
            if runner:
                runner.stop()
            hub.close_all()  # clients get 1001 and reconnect
            await asyncio.gather(*tasks, return_exceptions=True)
            await engine.dispose()

    app = FastAPI(
        title="Family NAS Photo Manager API",
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None,  # nothing outside docs/openapi.yaml is served
        redoc_url=None,
        openapi_url=None,
    )
    app.add_middleware(BodyLimit, max_bytes=settings.max_body_bytes)  # inside CORS: a 413 carries its headers
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "If-None-Match"],
        expose_headers=["ETag", "Retry-After", "X-Image-Variant"],
    )
    install_error_handlers(app)
    for module in (
        accounts, assets, changes, files, people, search, sets, sources, stream, system, tags, workers
    ):
        app.include_router(module.router, prefix=PREFIX)
    app.add_api_websocket_route(f"{PREFIX}/events", system.events_socket, name="openEventStream")
    return app
