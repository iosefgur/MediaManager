"""The worker's claim loops against a fake server and fake models. No model package, no download."""

from __future__ import annotations

import asyncio
import json
import struct
import time
import uuid
from pathlib import Path

import httpx
import pytest

from backend.ai.worker.api import Api, ApiError, Stopping
from backend.ai.worker.config import EMBEDDING_MODEL, FACE_MODEL, Config, ConfigError
from backend.ai.worker.errors import ImageUnreadable
from backend.ai.worker.runner import RECORD_BYTES, Worker

VEC512 = [1.0] + [0.0] * 511
VEC768 = [1.0] + [0.0] * 767


def reply(status: int, body: dict | list | None = None, *, content: bytes | None = None) -> httpx.Response:
    if content is not None:
        return httpx.Response(status, content=content)
    return httpx.Response(status, json=body) if body is not None else httpx.Response(status)


def error(status: int, code: str, **details) -> httpx.Response:
    body = {"code": code, "message": code}
    if details:
        body["details"] = details
    return httpx.Response(status, json=body)


class FakeServer:
    """Answers /api/v1/worker/*. `jobs[type]` is a list of WorkerJob dicts handed out once."""

    def __init__(self) -> None:
        self.jobs: dict[str, list[dict]] = {}
        self.claims: list[dict] = []
        self.completed: list[tuple[int, dict]] = []
        self.failed: list[tuple[int, dict]] = []
        self.beats: list[tuple[int, dict | None]] = []
        self.complete_response: dict[int, httpx.Response] = {}
        self.image_response: dict[int, httpx.Response] = {}
        self.beat_response: dict[int, httpx.Response] = {}
        self.claim_error: dict[str, httpx.Response] = {}  # by job type in the claim
        self.pages: list[bytes] = []
        self.page_calls: list[int] = []
        self.frame_calls: list[tuple[int, int]] = []
        self.frame_response: dict[tuple[int, int], httpx.Response] = {}

    def add(self, job_type: str, n: int = 1, lease: float = 300, **input_) -> list[int]:
        ids = []
        for _ in range(n):
            jid = len(self.all_ids()) + 1000
            self.jobs.setdefault(job_type, []).append(
                {
                    "id": jid,
                    "lease_token": str(uuid.uuid4()),
                    "lease_expires_at": "2030-01-01T00:00:00Z",
                    "lease_seconds": lease,
                    "attempt": 1,
                    "input": {"job_type": job_type, "asset_id": jid + 1, **input_},
                }
            )
            ids.append(jid)
        return ids

    def all_ids(self) -> list[int]:
        return [j["id"] for js in self.jobs.values() for j in js] + [i for i, _ in self.completed]

    def token(self, jid: int) -> str:
        return next(j["lease_token"] for js in self.jobs.values() for j in js if j["id"] == jid)

    async def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1")
        assert request.headers["authorization"] == "Bearer secret-token"
        if path == "/worker/jobs/claim":
            body = json.loads(request.content)
            self.claims.append(body)
            for t in body["job_types"]:
                if t in self.claim_error:
                    return self.claim_error[t]
            for t in body["job_types"]:
                queue = self.jobs.get(t, [])
                if queue:
                    taken, self.jobs[t] = queue[: body["limit"]], queue[body["limit"] :]
                    return reply(200, {"jobs": taken})
            await asyncio.sleep(0.005)
            return reply(200, {"jobs": []})
        parts = path.strip("/").split("/")
        if path.startswith("/worker/jobs/") and parts[3] == "frames":
            jid, index = int(parts[2]), int(parts[4])
            self.frame_calls.append((jid, index))
            return self.frame_response.get((jid, index), reply(200, content=f"frame{index}".encode()))
        if path.startswith("/worker/jobs/"):
            jid, action = int(parts[2]), parts[3]
            body = json.loads(request.content)
            if action == "heartbeat":
                self.beats.append((jid, body.get("progress")))
                return self.beat_response.get(jid, reply(200, {"lease_expires_at": "2030-01-01T00:00:00Z"}))
            if action == "complete":
                if jid in self.complete_response:
                    return self.complete_response[jid]
                self.completed.append((jid, body["result"]))
                return reply(204)
            if action == "fail":
                self.failed.append((jid, body))
                return reply(204)
        if path.startswith("/worker/assets/"):
            return self.image_response.get(int(parts[2]) - 1, reply(200, content=b"webp"))
        if path == "/worker/face-embeddings":
            n = int(request.url.params["after_id"])
            self.page_calls.append(n)
            index = len(self.page_calls) - 1
            return reply(200, content=self.pages[index] if index < len(self.pages) else b"")
        raise AssertionError(path)


class FakeModels:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.fail_text = False
        self.fail_detect: Exception | None = None
        self.delay = 0.0
        self.cluster_pages: list[bytes] = []
        self.cluster_started = asyncio.Event()

    def load_text(self) -> None:
        self.calls.append("load_text")

    def embed_text(self, text: str) -> list[float]:
        if self.fail_text:
            raise RuntimeError("boom")
        self.calls.append(f"text:{text}")
        return VEC768

    def use_batch(self, kind) -> None:
        self.calls.append(f"use:{kind}")

    def detect_faces(self, image: bytes) -> list[dict]:
        time.sleep(self.delay)
        if self.fail_detect:
            raise self.fail_detect
        return [{"box": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}, "detection_score": 0.9, "embedding": VEC512}]

    def embed_image(self, image: bytes) -> list[float]:
        time.sleep(self.delay)
        return VEC768

    def detect_video_frame(self, image: bytes) -> list[dict]:
        self.calls.append("frame:" + image.decode())
        if image == b"unreadable":
            raise ImageUnreadable("x")
        return [{"box": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}, "detection_score": 0.9,
                 "embedding": VEC512, "px": 50.0, "sharp": 100.0}]

    def build_tracks(self, candidates: list[dict]) -> list[dict]:
        self.merged = candidates
        return [{"frame": c["frame"], "track": 0, "box": c["box"], "detection_score": c["detection_score"],
                 "embedding": c["embedding"]} for c in candidates[:1]]

    def cluster(self, pages, cancelled) -> list[list[int]]:
        self.cluster_pages = pages
        for _ in range(100):
            if cancelled():
                from backend.ai.worker.errors import Cancelled

                raise Cancelled
            time.sleep(self.delay / 100 if self.delay else 0)
        return [[1, 2], [3, 4, 5]]


@pytest.fixture
def server():
    return FakeServer()


@pytest.fixture
def models():
    return FakeModels()


async def run_until(server, models, done, *, timeout=10.0, **kw):
    """Run a Worker until `done()` is true, then stop it. Returns the worker."""
    stop = asyncio.Event()
    api = Api("http://fake", "secret-token", stop, transport=httpx.MockTransport(server.handler), retry_delay=0.01)
    worker = Worker(api, models, stop, tick=0.01, idle_wait=0, backoff_cap=0.01, **kw)
    task = asyncio.create_task(worker.run())
    deadline = time.monotonic() + timeout
    while not done() and time.monotonic() < deadline and not task.done():
        await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, 10)
    await api.close()
    return worker


async def test_search_loop_embeds_text(server, models):
    (jid,) = server.add("embed_text", text="a beach")
    await run_until(server, models, lambda: server.completed)
    assert server.completed == [
        (jid, {"job_type": "embed_text", "model": EMBEDDING_MODEL, "embedding": VEC768})
    ]
    assert "text:a beach" in models.calls and models.calls[0] == "load_text"
    first = next(c for c in server.claims if c["job_types"] == ["embed_text"])
    assert first["models"] == {"embedding": EMBEDDING_MODEL} and first["limit"] == 1


async def test_text_model_failure_is_retried_later(server, models):
    models.fail_text = True
    (jid,) = server.add("embed_text", text="x")
    await run_until(server, models, lambda: server.failed)
    assert server.failed[0][0] == jid
    assert (server.failed[0][1]["action"], server.failed[0][1]["code"]) == ("retry", "model_error")


async def test_batches_in_turn(server, models):
    faces = server.add("detect_faces", 3)
    images = server.add("embed_image", 2)
    await run_until(
        server, models,
        lambda: len(server.completed) == 5 and any(c["job_types"] == ["cluster_faces"] for c in server.claims),
    )
    done = dict(server.completed)
    assert set(done) == set(faces + images)
    assert done[faces[0]] == {
        "job_type": "detect_faces", "model": FACE_MODEL,
        "faces": [{"box": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}, "detection_score": 0.9, "embedding": VEC512}],
    }
    assert done[images[0]] == {"job_type": "embed_image", "model": EMBEDDING_MODEL, "embedding": VEC768}
    by_type = {tuple(c["job_types"]): c for c in server.claims if c["wait_seconds"] == 0}
    assert by_type[("detect_faces",)]["limit"] == 8 and by_type[("detect_faces",)]["models"] == {"face": FACE_MODEL}
    assert by_type[("embed_image",)]["limit"] == 8 and by_type[("embed_image",)]["models"] == {"embedding": EMBEDDING_MODEL}
    assert by_type[("cluster_faces",)]["limit"] == 1
    assert [c for c in models.calls if c.startswith("use:")][:2] == ["use:face", "use:vision"]


async def test_idle_claim_offers_all_four(server, models):
    await run_until(server, models, lambda: any(len(c["job_types"]) == 4 for c in server.claims))
    combined = next(c for c in server.claims if len(c["job_types"]) == 4)
    assert set(combined["job_types"]) == {"detect_faces", "embed_image", "cluster_faces", "detect_video_faces"}
    assert combined["models"] == {"face": FACE_MODEL, "embedding": EMBEDDING_MODEL}


async def test_job_errors(server, models):
    gone, unready, bad_image, broken, lost, rejected = (
        server.add("detect_faces", 6)
    )
    server.image_response[gone] = error(404, "not_found")
    server.image_response[unready] = error(404, "preview_not_ready")
    server.complete_response[lost] = error(409, "lease_lost")
    server.complete_response[rejected] = error(422, "validation_failed")

    # the fake model decides by the image bytes the fake server sends
    server.image_response[bad_image] = reply(200, content=b"unreadable")
    server.image_response[broken] = reply(200, content=b"broken")
    original = models.detect_faces

    def by_bytes(image: bytes):
        if image == b"unreadable":
            raise ImageUnreadable("x")
        if image == b"broken":
            raise RuntimeError("boom")
        return original(image)

    models.detect_faces = by_bytes
    await run_until(server, models, lambda: len(server.failed) >= 4)
    failed = {jid: (b["action"], b["code"]) for jid, b in server.failed}
    assert failed[unready] == ("retry", "preview_not_ready")
    assert failed[bad_image] == ("give_up", "image_unreadable")
    assert failed[broken] == ("retry", "model_error")
    assert failed[rejected] == ("give_up", "result_rejected")
    assert gone not in failed and lost not in failed  # nothing to report: they are not ours any more


async def test_model_mismatch_on_claim_stops_that_kind(server, models):
    server.claim_error["detect_faces"] = error(409, "model_mismatch", kind="face", active=FACE_MODEL)
    server.claim_error["cluster_faces"] = error(409, "model_mismatch", kind="face", active=FACE_MODEL)
    server.add("embed_image", 1)
    worker = await run_until(server, models, lambda: server.completed)
    assert {"detect_faces", "cluster_faces"} <= worker.disabled
    assert "embed_image" not in worker.disabled and len(server.completed) == 1
    n = sum(c["job_types"] == ["detect_faces"] for c in server.claims)
    assert n == 1  # offered once, never again


async def test_model_mismatch_on_complete_releases_job(server, models):
    (jid,) = server.add("embed_image", 1)
    server.complete_response[jid] = error(409, "model_mismatch", kind="embedding")
    worker = await run_until(server, models, lambda: server.failed)
    assert server.failed[0][1]["action"] == "release"
    assert {"embed_image", "embed_text"} <= worker.disabled


async def test_revoked_token_stops_the_worker(server, models):
    server.claim_error["embed_text"] = error(401, "unauthenticated")
    server.claim_error["detect_faces"] = error(401, "unauthenticated")
    stop = asyncio.Event()
    api = Api("http://fake", "secret-token", stop, transport=httpx.MockTransport(server.handler))
    worker = Worker(api, models, stop, tick=0.01, idle_wait=0)
    await asyncio.wait_for(worker.run(), 10)
    assert stop.is_set()


async def test_heartbeats_cover_waiting_jobs(server, models):
    models.delay = 0.35
    ids = server.add("detect_faces", 3, lease=0.3)
    await run_until(server, models, lambda: len(server.completed) == 3)
    beaten = {jid for jid, _ in server.beats}
    assert beaten == set(ids)  # also the two that waited their turn
    last_job = max(ids)
    assert sum(1 for jid, _ in server.beats if jid == last_job) >= 2


async def test_shutdown_gives_waiting_jobs_back(server, models):
    models.delay = 0.3
    first, second, third = server.add("detect_faces", 3)
    stop_after = lambda: server.completed or server.beats  # noqa: E731  - the first job is under way
    await run_until(server, models, stop_after)
    released = {jid for jid, b in server.failed if b["action"] == "release"}
    finished = {jid for jid, _ in server.completed}
    assert finished | released == {first, second, third}
    assert released and not (finished & released)


async def test_cluster_job_pages_progress_and_result(server, models):
    def page(ids):
        return b"".join(struct.pack("<q", i) + bytes(2048) for i in ids)

    (jid,) = server.add("cluster_faces", 1, lease=0.3, face_count=7)
    server.jobs["cluster_faces"][0]["input"].pop("asset_id")
    server.pages = [page([1, 2, 3, 4, 5]), page([6, 7])]
    models.delay = 0.5
    await run_until(server, models, lambda: server.completed)
    assert server.page_calls == [0, 5, 7]  # after_id is the last ID received; an empty page ends it
    assert server.completed == [
        (jid, {"job_type": "cluster_faces", "model": FACE_MODEL, "clusters": [[1, 2], [3, 4, 5]]})
    ]
    assert len(models.cluster_pages) == 2 and all(len(p) % RECORD_BYTES == 0 for p in models.cluster_pages)
    progress = [p for i, p in server.beats if i == jid and p]
    assert progress and progress[-1] == {"done": 7, "total": 7}


async def test_cluster_job_stops_when_the_lease_is_lost(server, models):
    (jid,) = server.add("cluster_faces", 1, lease=0.3, face_count=1)
    server.jobs["cluster_faces"][0]["input"].pop("asset_id")
    server.pages = [b"".join([struct.pack("<q", 1) + bytes(2048)])]
    models.delay = 5.0
    server.beat_response[jid] = error(409, "lease_lost")
    await run_until(server, models, lambda: server.beats, timeout=5)
    assert not server.completed and not any(j == jid for j, _ in server.failed)


async def test_api_repeats_after_server_errors_and_honours_stop():
    stop = asyncio.Event()
    attempts = []

    def handler(request):
        attempts.append(1)
        return httpx.Response(503) if len(attempts) < 3 else httpx.Response(204)

    api = Api("http://fake", "t", stop, transport=httpx.MockTransport(handler), retry_delay=0.01)
    await api.complete(1, "tok", {"job_type": "embed_text"})
    assert len(attempts) == 3

    always = Api("http://fake", "t", stop, transport=httpx.MockTransport(lambda r: httpx.Response(500)), retry_delay=0.01)
    task = asyncio.create_task(always.complete(1, "tok", {}))
    await asyncio.sleep(0.05)
    stop.set()
    with pytest.raises(Stopping):
        await asyncio.wait_for(task, 2)
    with pytest.raises(ApiError) as e:  # at shutdown a release is tried twice, then dropped
        await always.fail(1, "tok", "release", at_shutdown=True)
    assert e.value.code == "unreachable"
    await api.close()
    await always.close()


async def test_api_error_codes():
    stop = asyncio.Event()
    api = Api("http://fake", "t", stop, transport=httpx.MockTransport(
        lambda r: error(409, "model_mismatch", kind="face", active={"name": "x"})))
    with pytest.raises(ApiError) as e:
        await api.claim(["detect_faces"], {}, 1, 0)
    assert (e.value.status, e.value.code, e.value.details["kind"]) == (409, "model_mismatch", "face")
    await api.close()


def test_config(monkeypatch, tmp_path):
    with pytest.raises(ConfigError):
        Config.from_env({})
    cfg = Config.from_env({"MM_WORKER_TOKEN": "tok-123", "MM_MODEL_DIR": str(tmp_path), "MM_SERVER_URL": "http://h:1/"})
    assert cfg.server_url == "http://h:1" and cfg.threads == 2 and "tok-123" not in repr(cfg)
    repo = Path(__file__).resolve().parents[3]
    with pytest.raises(ConfigError):
        Config.from_env({"MM_WORKER_TOKEN": "t", "MM_MODEL_DIR": str(repo / "models")})
    with pytest.raises(ConfigError):
        Config.from_env({"MM_WORKER_TOKEN": "t", "MM_WORKER_THREADS": "0"})
    with pytest.raises(ConfigError):
        Config.from_env({"MM_WORKER_TOKEN": "t", "MM_SERVER_URL": "ftp://x"})


FRAMES = [{"index": i, "ms": 1000 + 10000 * i, "width": 640, "height": 480} for i in range(3)]


async def test_video_job_comes_after_the_photo_round_and_returns_tracks(server, models):
    (photo,) = server.add("detect_faces")
    (video,) = server.add("detect_video_faces", duration_ms=40000, frames=FRAMES)
    await run_until(server, models, lambda: len(server.completed) == 2)
    done = dict(server.completed)
    assert done[video] == {
        "job_type": "detect_video_faces", "model": FACE_MODEL, "method": "tracks-1", "frames_read": 3,
        "faces": [{"frame": 0, "track": 0, "box": {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2},
                   "detection_score": 0.9, "embedding": VEC512}],
    }
    assert photo in done
    assert [i for _, i in server.frame_calls] == [0, 1, 2]  # one request per frame, in order
    assert [c["ms"] for c in models.merged] == [1000, 11000, 21000]
    # the photo job was claimed (and finished) before the first claim of a video job
    order = [c["job_types"] for c in server.claims if c["wait_seconds"] == 0]
    first_video = order.index(["detect_video_faces"])
    assert ["detect_faces"] in order[:first_video] and ["cluster_faces"] in order[:first_video]
    video_claim = next(c for c in server.claims if c["job_types"] == ["detect_video_faces"])
    assert video_claim["limit"] == 1 and video_claim["models"] == {"face": FACE_MODEL}
    assert "use:face" in models.calls


async def test_video_job_is_not_claimed_while_photo_work_remains(server, models):
    server.add("detect_faces", 3)
    server.add("detect_video_faces", frames=FRAMES)
    await run_until(server, models, lambda: len(server.completed) == 4)
    claims = [c["job_types"] for c in server.claims if c["wait_seconds"] == 0]
    # a video claim only after a round that offered all three photo types and leased nothing
    first_video = claims.index(["detect_video_faces"])
    last_photo_lease = max(i for i, c in enumerate(claims) if c == ["detect_faces"])
    assert first_video > last_photo_lease


async def test_video_job_skips_unreadable_frames(server, models):
    (video,) = server.add("detect_video_faces", frames=FRAMES)
    server.frame_response[(video, 1)] = reply(200, content=b"unreadable")
    models.delay = 0
    await run_until(server, models, lambda: server.completed)
    result = dict(server.completed)[video]
    assert result["frames_read"] == 2
    assert len(models.merged) == 2


async def test_video_job_with_no_readable_frame_gives_up(server, models):
    (video,) = server.add("detect_video_faces", frames=FRAMES[:1])
    server.frame_response[(video, 0)] = reply(200, content=b"unreadable")
    await run_until(server, models, lambda: server.failed)
    assert (server.failed[0][1]["action"], server.failed[0][1]["code"]) == ("give_up", "image_unreadable")


async def test_video_job_with_a_missing_frame_is_dropped_and_wrong_model_is_released(server, models):
    gone, rejected = server.add("detect_video_faces", 2, frames=FRAMES[:1])
    server.frame_response[(gone, 0)] = error(404, "not_found")
    server.complete_response[rejected] = error(422, "validation_failed")
    await run_until(server, models, lambda: server.failed)
    failed = {jid: (b["action"], b["code"]) for jid, b in server.failed}
    assert failed == {rejected: ("give_up", "result_rejected")}  # `gone` is not ours any more: nothing to report
