"""Claim loops of the worker (docs/architecture.md, "AI worker": loops, batches and leases).

Two loops run in one process:
- the search loop: `embed_text`, one job per claim, long poll 25 s, the text model stays loaded;
- the batch loop: `detect_faces` (8), `embed_image` (8) and `cluster_faces` (1) in turn without waiting;
  when a whole round finds nothing, one claim of `detect_video_faces` (1, no wait: videos come after all
  photo work), and if that finds nothing too, one claim of all four with a 25 s wait.

Nothing here imports numpy or onnxruntime: `models` is any object with the methods listed in `Models`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import struct
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from backend.ai.worker.api import Api, ApiError, Stopping
from backend.ai.worker.config import (
    EMBEDDING_MODEL,
    FACE_MODEL,
    KIND_OF_JOB,
    MODEL_OF_KIND,
    VIDEO_METHOD,
)
from backend.ai.worker.errors import Cancelled, ImageUnreadable

log = logging.getLogger("worker")

RECORD_BYTES = 2056  # int64 face ID + 512 float32, little-endian (getFaceEmbeddings)
PAGE_FACES = 5000
BATCH_ORDER = (("detect_faces", 8), ("embed_image", 8), ("cluster_faces", 1))
VIDEO_JOB = "detect_video_faces"  # claimed only after a round of BATCH_ORDER leased nothing
IDLE_WAIT = 25


class Models(Protocol):
    def load_text(self) -> None: ...
    def embed_text(self, text: str) -> list[float]: ...
    def use_batch(self, kind: str | None) -> None:
        """Load what `kind` ("face" or "vision") needs and free the other large model."""

    def detect_faces(self, image: bytes) -> list[dict]: ...
    def embed_image(self, image: bytes) -> list[float]: ...
    def detect_video_frame(self, image: bytes) -> list[dict]:
        """Candidate faces of one frame: `box`, `detection_score`, `embedding`, `px`, `sharp`."""

    def build_tracks(self, candidates: list[dict]) -> list[dict]:
        """Result `faces` of `detect_video_faces` from candidates that also carry `frame` and `ms`."""

    def cluster(self, pages: list[bytes], cancelled: Callable[[], bool]) -> list[list[int]]: ...


@dataclass(eq=False)
class JobState:
    job: dict
    last_beat: float
    progress: dict | None = None
    done: bool = False  # finished, failed or given back: nothing more to do for it
    lost: bool = False  # the lease belongs to somebody else
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def id(self) -> int:
        return self.job["id"]

    @property
    def token(self) -> str:
        return self.job["lease_token"]


class Worker:
    def __init__(
        self,
        api: Api,
        models: Models,
        stop: asyncio.Event,
        *,
        tick: float = 5.0,
        idle_wait: int = IDLE_WAIT,
        clock: Callable[[], float] = time.monotonic,
        backoff_cap: float = 60.0,
    ) -> None:
        self.api = api
        self.models = models
        self.stop = stop
        self.tick = tick
        self.idle_wait = idle_wait
        self.clock = clock
        self.backoff_cap = backoff_cap
        self.disabled: set[str] = set()  # job types not offered any more (model mismatch, no model)
        self.handled: dict[str, int] = {}  # per job type, for the final log line

    # ------------------------------------------------------------------ control

    async def run(self) -> None:
        loops = [asyncio.create_task(self.search_loop()), asyncio.create_task(self.batch_loop())]
        try:
            await asyncio.gather(*loops)
        finally:
            for t in loops:
                t.cancel()
            await asyncio.gather(*loops, return_exceptions=True)
            log.info("stopped; jobs done: %s", self.handled or "none")

    async def _until_stop(self, awaitable: Awaitable[Any]) -> Any:
        task = asyncio.ensure_future(awaitable)
        stopper = asyncio.ensure_future(self.stop.wait())
        try:
            await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
            if task.done():
                return task.result()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            raise Stopping
        finally:
            stopper.cancel()

    async def _sleep(self, seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.stop.wait(), timeout=seconds)

    def _models_for(self, job_types: list[str]) -> dict:
        return {k: MODEL_OF_KIND[k] for k in {KIND_OF_JOB[t] for t in job_types}}

    def _disable_kind(self, kind: str) -> None:
        for job_type, k in KIND_OF_JOB.items():
            if k == kind:
                self.disabled.add(job_type)

    async def _claim(self, job_types: list[str], limit: int, wait: int, failures: list[int]) -> list[dict]:
        """One claim. Errors are handled here: returns [] after a pause, or stops offering a type."""
        try:
            jobs = await self._until_stop(
                self.api.claim(job_types, self._models_for(job_types), limit, wait)
            )
            failures[0] = 0
            return jobs
        except Stopping:
            return []
        except ApiError as exc:
            if exc.status == 401:
                log.error("the server does not accept the worker token (revoked or wrong); stopping")
                self.stop.set()
                return []
            if exc.status == 409 and exc.code == "model_mismatch":
                kind = str(exc.details.get("kind", ""))
                log.error(
                    "the server uses another %s model (%s); this worker no longer offers its jobs. "
                    "Reconfigure the worker or the server.", kind, exc.details.get("active"))
                if kind in MODEL_OF_KIND:
                    self._disable_kind(kind)
                else:
                    self.disabled.update(job_types)
                return []
            log.warning("claim failed: %s", exc.code)
        except Exception as exc:
            log.warning("claim failed: %s", type(exc).__name__)
        failures[0] += 1
        await self._sleep(min(2.0**failures[0], self.backoff_cap))
        return []

    # ------------------------------------------------------------------ search loop

    async def search_loop(self) -> None:
        if "embed_text" in self.disabled:
            return
        try:
            await self._until_stop(asyncio.to_thread(self.models.load_text))
        except Stopping:
            return
        except Exception as exc:
            log.error("cannot load the text model (%s); search embeddings are off", type(exc).__name__)
            self.disabled.add("embed_text")
            return
        failures = [0]
        while not self.stop.is_set() and "embed_text" not in self.disabled:
            jobs = await self._claim(["embed_text"], 1, self.idle_wait, failures)
            for job in jobs:
                st = JobState(job, self.clock())
                await self._finish_job(st, self._text_job(st))

    async def _text_job(self, st: JobState) -> dict | None:
        text = st.job["input"]["text"]
        try:
            vec = await asyncio.to_thread(self.models.embed_text, text)
        except Exception as exc:
            log.warning("job %s: text model failed (%s)", st.id, type(exc).__name__)
            await self._fail(st, "retry", "model_error", type(exc).__name__)
            return None
        return {"job_type": "embed_text", "model": EMBEDDING_MODEL, "embedding": vec}

    # ------------------------------------------------------------------ batch loop

    def _enabled(self) -> list[str]:
        """Job types the idle claim offers: the three of the photo round and the video job."""
        return [t for t in [*(t for t, _ in BATCH_ORDER), VIDEO_JOB] if t not in self.disabled]

    async def batch_loop(self) -> None:
        failures = [0]
        while not self.stop.is_set():
            if not self._enabled():
                log.warning("no job type left to offer; the batch loop ends")
                return
            got = False
            for job_type, limit in BATCH_ORDER:
                if job_type in self.disabled or self.stop.is_set():
                    continue
                jobs = await self._claim([job_type], limit, 0, failures)
                if jobs:
                    got = True
                    await self._run_batch(job_type, jobs)
            if not got and not self.stop.is_set() and VIDEO_JOB not in self.disabled:
                jobs = await self._claim([VIDEO_JOB], 1, 0, failures)
                if jobs:
                    got = True
                    await self._run_batch(VIDEO_JOB, jobs)
            if not got and not self.stop.is_set() and self._enabled():
                jobs = await self._claim(self._enabled(), 8, self.idle_wait, failures)
                if jobs:
                    await self._run_batch(jobs[0]["input"]["job_type"], jobs)

    async def _run_batch(self, job_type: str, jobs: list[dict]) -> None:
        now = self.clock()
        states = [JobState(j, now) for j in jobs]
        beat = asyncio.create_task(self._heartbeats(states))
        try:
            kind = {"detect_faces": "face", VIDEO_JOB: "face", "embed_image": "vision"}.get(job_type)
            try:
                await asyncio.to_thread(self.models.use_batch, kind)
            except Exception as exc:
                log.error("cannot load the %s model (%s)", job_type, type(exc).__name__)
                for st in states:
                    await self._fail(st, "release", "model_error", "model could not be loaded")
                self.disabled.add(job_type)
                return
            for st in states:
                if self.stop.is_set():
                    break
                if st.done or st.lost:
                    continue
                if job_type == "cluster_faces":
                    work = self._cluster_job(st)
                elif job_type == VIDEO_JOB:
                    work = self._video_job(st)
                else:
                    work = self._image_job(job_type, st)
                await self._finish_job(st, work)
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat
            for st in states:  # shutdown: hand back what was not started
                if not st.done and not st.lost:
                    await self._fail(st, "release", "released", "", at_shutdown=True)

    async def _heartbeats(self, states: list[JobState]) -> None:
        """Keep every unfinished job of the batch alive, also those waiting, every third of its lease."""
        while True:
            await asyncio.sleep(self.tick)
            for st in states:
                if st.done or st.lost:
                    continue
                if self.clock() - st.last_beat < st.job["lease_seconds"] / 3:
                    continue
                st.last_beat = self.clock()
                try:
                    await self.api.heartbeat(st.id, st.token, st.progress)
                except ApiError as exc:
                    if exc.status == 409:
                        log.info("job %s: lease lost", st.id)
                        st.lost = True
                        st.cancel.set()
                    else:
                        log.warning("heartbeat of job %s failed: %s", st.id, exc.code)
                except Stopping:
                    return
                except Exception as exc:
                    log.warning("heartbeat of job %s failed: %s", st.id, type(exc).__name__)

    # ------------------------------------------------------------------ one job

    async def _finish_job(self, st: JobState, work: Awaitable[dict | None]) -> None:
        """Run `work` (returns the result, or None if it already failed the job) and deliver it."""
        try:
            result = await work
        except Stopping:
            return  # the caller releases the job
        except ApiError as exc:
            await self._handle_api_error(st, exc, during="work")
            return
        except Exception as exc:  # a bug: never lose the loop; the job will be retried
            log.error("job %s crashed: %s", st.id, type(exc).__name__)
            await self._fail(st, "retry", "worker_error", type(exc).__name__)
            return
        if result is None or st.done or st.lost:
            return
        try:
            await self.api.complete(st.id, st.token, result)
        except Stopping:
            return
        except ApiError as exc:
            await self._handle_api_error(st, exc, during="complete")
            return
        st.done = True
        jt = result["job_type"]
        self.handled[jt] = self.handled.get(jt, 0) + 1

    async def _handle_api_error(self, st: JobState, exc: ApiError, during: str) -> None:
        if exc.status == 409 and exc.code == "lease_lost":
            log.info("job %s: lease lost", st.id)
            st.lost = True
        elif exc.status == 409 and exc.code == "model_mismatch":
            kind = KIND_OF_JOB[st.job["input"]["job_type"]]
            log.error("the server's %s model changed; giving job %s back", kind, st.id)
            self._disable_kind(kind)
            await self._fail(st, "release", "model_mismatch", "")
        elif exc.status in (403, 404) and exc.code in ("not_found", "forbidden"):
            log.info("job %s: gone (%s)", st.id, exc.code)
            st.lost = True  # the photo or the lease is gone; the server has nothing to wait for
        elif exc.status == 404 and exc.code == "preview_not_ready":
            await self._fail(st, "retry", "preview_not_ready", "")
        elif exc.status in (413, 422):
            log.error("job %s: the server rejected the result (%s)", st.id, exc.code)
            await self._fail(st, "give_up", "result_rejected", exc.code)
        else:
            log.warning("job %s: %s failed with %s", st.id, during, exc.code)
            await self._fail(st, "retry", "api_error", exc.code)

    async def _fail(
        self, st: JobState, action: str, code: str, message: str, *, at_shutdown: bool = False
    ) -> None:
        if st.done:
            return
        try:
            await self.api.fail(st.id, st.token, action, code, message, at_shutdown=at_shutdown)
            st.done = True
        except ApiError as exc:
            if exc.status == 409:
                st.lost = True
            else:
                log.warning("job %s: cannot record %s (%s)", st.id, action, exc.code)
        except Stopping:
            pass

    async def _image_job(self, job_type: str, st: JobState) -> dict | None:
        asset_id = st.job["input"]["asset_id"]
        image = await self._until_stop(self.api.image(asset_id))
        try:
            if job_type == "detect_faces":
                faces = await asyncio.to_thread(self.models.detect_faces, image)
                return {"job_type": "detect_faces", "model": FACE_MODEL, "faces": faces}
            vec = await asyncio.to_thread(self.models.embed_image, image)
            return {"job_type": "embed_image", "model": EMBEDDING_MODEL, "embedding": vec}
        except ImageUnreadable:
            await self._fail(st, "give_up", "image_unreadable", "")
        except Exception as exc:
            log.warning("job %s: model failed (%s)", st.id, type(exc).__name__)
            await self._fail(st, "retry", "model_error", type(exc).__name__)
        return None

    async def _video_job(self, st: JobState) -> dict | None:
        """Read the frames one by one, find the faces, merge them into tracks (`tracks.py`)."""
        frames = st.job["input"]["frames"]
        total = len(frames)
        st.progress = {"done": 0, "total": total}
        candidates: list[dict] = []
        read = 0
        for frame in frames:
            if st.lost:
                return None
            image = await self._until_stop(self.api.video_frame(st.id, frame["index"]))
            try:
                found = await asyncio.to_thread(self.models.detect_video_frame, image)
            except ImageUnreadable:
                log.warning("job %s: frame %s is unreadable; skipped", st.id, frame["index"])
                continue
            except Exception as exc:
                log.warning("job %s: model failed (%s)", st.id, type(exc).__name__)
                await self._fail(st, "retry", "model_error", type(exc).__name__)
                return None
            read += 1
            st.progress = {"done": read, "total": total}
            candidates += [{**f, "frame": frame["index"], "ms": frame["ms"]} for f in found]
        if read == 0:
            await self._fail(st, "give_up", "image_unreadable", "no frame could be read")
            return None
        try:
            faces = await asyncio.to_thread(self.models.build_tracks, candidates)
        except Exception as exc:
            log.warning("job %s: merging failed (%s)", st.id, type(exc).__name__)
            await self._fail(st, "retry", "model_error", type(exc).__name__)
            return None
        return {
            "job_type": VIDEO_JOB,
            "model": FACE_MODEL,
            "method": VIDEO_METHOD,
            "frames_read": read,
            "faces": faces,
        }

    async def _cluster_job(self, st: JobState) -> dict | None:
        total = int(st.job["input"].get("face_count", 0))
        pages: list[bytes] = []
        after, done = 0, 0
        while True:
            if st.lost:
                return None
            data = await self._until_stop(self.api.face_embeddings(after, PAGE_FACES))
            if not data:
                break
            if len(data) % RECORD_BYTES:
                await self._fail(st, "retry", "bad_embeddings", "page is not a whole number of records")
                return None
            n = len(data) // RECORD_BYTES
            after = struct.unpack_from("<q", data, (n - 1) * RECORD_BYTES)[0]
            pages.append(data)
            done += n
            st.progress = {"done": done, "total": max(total, done)}
        if self.stop.is_set():
            raise Stopping
        stopper = lambda: st.cancel.is_set() or self.stop.is_set()  # noqa: E731
        try:
            groups = await asyncio.to_thread(self.models.cluster, pages, stopper)
        except Cancelled:
            raise Stopping from None
        except Exception as exc:
            log.warning("job %s: grouping failed (%s)", st.id, type(exc).__name__)
            await self._fail(st, "retry", "model_error", type(exc).__name__)
            return None
        return {"job_type": "cluster_faces", "model": FACE_MODEL, "clusters": groups}
