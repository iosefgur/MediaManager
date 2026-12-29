"""AI workers: registration by the admin, and the protocol the worker on the PC speaks.

The worker authenticates with its own token (`workerToken`, valid only on `/worker/*`; the guard
refuses session tokens there and worker tokens everywhere else). It never sees the database.
What a result means (faces, embeddings, groups) is stored by `backend.ai.store`; this module checks
the lease, the model and the shape of the result first (docs/architecture.md, "AI worker").
"""

from __future__ import annotations

import asyncio
import importlib
import json
import math
import struct
import time
import uuid
from typing import Annotated, Literal

from fastapi import Path as FPath
from fastapi import Query, Request, Response
from pydantic import Field, StringConstraints, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from backend.api.common import Body, Id, PathId, audit, visible_asset
from backend.api.errors import ApiError
from backend.api.guard import Config, Engine, User, Worker, new_router, role
from backend.core import videofaces
from backend.core.jobs import enqueue, fail_job, keep_first
from backend.core.security import new_token
from backend.core.serialize import iso

router = new_router()

WorkerJobType = Literal[
    "embed_text", "answer_question", "detect_faces", "detect_video_faces", "embed_image", "cluster_faces",
    "describe_image",
]
_KIND_OF_JOB = {
    "detect_faces": "face",
    "detect_video_faces": "face",
    "cluster_faces": "face",
    "embed_image": "embedding",
    "embed_text": "embedding",
}
_SERVED = tuple(_KIND_OF_JOB)  # captions and answers are specified later: never leased now
_EMBEDDING_DIMS = {"detect_faces": 512, "embed_image": 768, "embed_text": 768}
_POLL_SECONDS = 2.0  # a notification may be lost, and a retried job becomes due without one


# ---------------------------------------------------------------- Registration (admin)


def _worker_dict(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "job_types": list(row["job_types"]),
        "last_seen_at": iso(row["last_seen_at"]),
        "revoked_at": iso(row["revoked_at"]),
    }


_WORKER_COLUMNS = "id, name, job_types, last_seen_at, revoked_at"


@router.get("/workers", operation_id="listWorkers", **role("admin"))
async def list_workers(user: User, engine: Engine) -> dict:
    async with engine.connect() as conn:
        rows = (
            await conn.execute(text(f"SELECT {_WORKER_COLUMNS} FROM workers ORDER BY id"))
        ).mappings().all()
    return {"items": [_worker_dict(r) for r in rows]}


class CreateWorkerBody(Body):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


@router.post("/workers", operation_id="createWorker", status_code=201, **role("admin"))
async def create_worker(body: CreateWorkerBody, user: User, engine: Engine) -> dict:
    token, digest = new_token()
    try:
        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO workers (name, token_hash, created_by) VALUES (:n, :h, :u)"
                        f" RETURNING {_WORKER_COLUMNS}"
                    ),
                    {"n": body.name, "h": digest, "u": user.id},
                )
            ).mappings().one()
            await audit(conn, user.id, "worker.create", "worker", row["id"])  # never the token
    except IntegrityError:
        raise ApiError(409, "already_exists", "a worker with that name exists") from None
    return {"worker": _worker_dict(row), "token": token}


@router.delete("/workers/{id}", operation_id="revokeWorker", status_code=204, **role("admin"))
async def revoke_worker(id: PathId, user: User, engine: Engine) -> Response:
    async with engine.begin() as conn:
        done = (
            await conn.execute(
                text(
                    "UPDATE workers SET revoked_at = coalesce(revoked_at, now()) WHERE id = :id"
                    " RETURNING id"
                ),
                {"id": id},
            )
        ).first()
        if done is None:
            raise ApiError(404, "not_found", "no such worker")
        await audit(conn, user.id, "worker.revoke", "worker", id)
    return Response(status_code=204)


# ---------------------------------------------------------------- Claiming


class ModelRef(Body):
    provider: Literal["local", "gemini"]
    name: Annotated[str, Field(min_length=1, max_length=100)]
    version: Annotated[str, Field(min_length=1, max_length=100)]


class Models(Body):
    face: ModelRef | None = None
    embedding: ModelRef | None = None


class ClaimBody(Body):
    job_types: Annotated[list[WorkerJobType], Field(min_length=1, max_length=7)]
    models: Models
    limit: Annotated[int, Field(ge=1, le=32)] = 1
    wait_seconds: Annotated[int, Field(ge=0, le=25)] = 25

    @model_validator(mode="after")
    def _models_for_types(self):
        for job_type in self.job_types:
            kind = _KIND_OF_JOB.get(job_type)
            if kind is not None and getattr(self.models, kind) is None:
                raise ValueError(f"models.{kind} is needed for {job_type}")
        return self


def _ref(row) -> dict:
    return {"provider": row["provider"], "name": row["name"], "version": row["version"]}


async def _active_model(conn: AsyncConnection, kind: str):
    return (
        await conn.execute(
            text(
                "SELECT id, provider, name, version FROM ai_models WHERE kind = :k AND is_active"
            ),
            {"k": kind},
        )
    ).mappings().first()


async def _use_models(engine: AsyncEngine, wanted: dict[str, ModelRef]) -> None:
    """`use_ai_model` for each kind, each in its own short transaction (409 `model_mismatch`)."""
    for kind, ref in wanted.items():
        async with engine.begin() as conn:
            model_id = (
                await conn.execute(
                    text("SELECT use_ai_model(:k, :p, :n, :v)"),
                    {"k": kind, "p": ref.provider, "n": ref.name, "v": ref.version},
                )
            ).scalar_one()
        if model_id is None:
            async with engine.connect() as conn:
                active = await _active_model(conn, kind)
            raise ApiError(
                409,
                "model_mismatch",
                f"another {kind} model is in use",
                {"kind": kind, "active": _ref(active) if active else None},
            )


async def _job_input(conn: AsyncConnection, row, face_model: int | None) -> dict:
    job_type = row["job_type"]
    if job_type == "embed_text":
        payload = row["payload"] or {}
        return {"job_type": job_type, "text": payload.get("text") or row["dedupe_key"]}
    if job_type == "cluster_faces":
        count = 0
        if face_model is not None:
            count = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM faces f JOIN assets a ON a.id = f.asset_id"
                        " WHERE f.model_id = :m AND f.person_status IN ('none', 'suggested')"
                        f" AND f.video_ms IS NULL AND {visible_asset('a')}"
                    ),
                    {"m": face_model},
                )
            ).scalar_one()
        return {"job_type": job_type, "face_count": count}
    if job_type == "detect_video_faces":
        duration = (
            await conn.execute(text("SELECT duration_ms FROM assets WHERE id = :a"), {"a": row["asset_id"]})
        ).scalar_one_or_none()
        frames = [
            {"index": i, "ms": f["ms"], "width": f["width"], "height": f["height"]}
            for i, f in enumerate((row["payload"] or {}).get("frames") or [])
        ]
        return {
            "job_type": job_type, "asset_id": row["asset_id"],
            "duration_ms": duration if duration and duration > 0 else None, "frames": frames,
        }
    return {"job_type": job_type, "asset_id": row["asset_id"]}


async def _drop_without_frames(conn: AsyncConnection, settings, rows: list) -> list:
    """A `detect_video_faces` job whose frames are gone from the server's disk (cleaned up, the
    folder moved) is not handed out: it fails at once without a retry (`frames_missing`) and the
    frames are taken again (`sample_video_frames`). Returns the rows that are left."""
    kept = []
    for r in rows:
        if r["job_type"] == "detect_video_faces" and not await asyncio.to_thread(
            videofaces.frames_present, settings.data_dir, r["asset_id"], (r["payload"] or {}).get("frames") or []
        ):
            await conn.execute(
                text("SELECT fail_job(:id, :tok, 'frames_missing', 'the frames are gone', false, false)"),
                {"id": r["id"], "tok": r["lease_token"]},
            )
            await enqueue(conn, "sample_video_frames", f"asset:{r['asset_id']}", r["asset_id"])
        else:
            kept.append(r)
    return kept


_OFFER_SECONDS = 60  # a type offered in the last minute still counts (search needs `embed_text`)


async def _record_offer(
    conn: AsyncConnection, offers: dict[int, dict[str, float]], worker_id: int, types: list[str]
) -> list[str]:
    """Every type this worker offered in the last `_OFFER_SECONDS`, over all its claim loops.

    A worker runs several claim loops, each naming only its own types; `workers.job_types` must be
    the union, or one loop would hide the types of another. The times are kept in the app's state
    (one server process); after a restart a worker starts from what the database remembers.
    """
    now = time.monotonic()
    mine = offers.get(worker_id)
    if mine is None:
        row = (
            await conn.execute(
                text(
                    "SELECT job_types, extract(epoch FROM now() - last_seen_at) AS age"
                    " FROM workers WHERE id = :id"
                ),
                {"id": worker_id},
            )
        ).first()
        mine = offers[worker_id] = {}
        if row is not None and row.age is not None and row.age < _OFFER_SECONDS:
            mine.update({t: now - float(row.age) for t in row.job_types})
    for t in types:
        mine[t] = now
    for t in [t for t, at in mine.items() if now - at >= _OFFER_SECONDS]:
        del mine[t]
    return sorted(mine)


@router.post("/worker/jobs/claim", operation_id="claimJobs", **role("worker"))
async def claim_jobs_route(
    body: ClaimBody, request: Request, worker: Worker, engine: Engine, settings: Config
) -> dict:
    types = list(dict.fromkeys(body.job_types))
    offers = request.app.state.offers
    async with engine.begin() as conn:
        offered = await _record_offer(conn, offers, worker.id, types)
        await conn.execute(
            text(
                "UPDATE workers SET last_seen_at = now(), job_types = CAST(:t AS text[])"
                " WHERE id = :id"
            ),
            {"t": offered, "id": worker.id},
        )
    wanted = {
        kind: getattr(body.models, kind)
        for kind in dict.fromkeys(_KIND_OF_JOB[t] for t in types if t in _KIND_OF_JOB)
    }
    await _use_models(engine, wanted)
    claimable = [t for t in types if t in _SERVED]

    deadline = time.monotonic() + body.wait_seconds
    wake = request.app.state.wake
    while True:
        rows: list = []
        if claimable:
            async with engine.begin() as conn:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT c.*, t.lease_seconds FROM claim_jobs('worker', CAST(:t AS text[]),"
                            " :n, :w) c JOIN job_types t ON t.job_type = c.job_type"
                        ),
                        {"t": claimable, "n": body.limit, "w": worker.id},
                    )
                ).mappings().all()
                rows = await keep_first(conn, rows, body.limit)  # SQL may lease too many
                rows = await _drop_without_frames(conn, settings, rows)
                if rows:
                    face = await _active_model(conn, "face")
                    jobs = [
                        {
                            "id": r["id"],
                            "lease_token": str(r["lease_token"]),
                            "lease_expires_at": iso(r["lease_expires_at"]),
                            "lease_seconds": r["lease_seconds"],
                            "attempt": r["attempts"],
                            "input": await _job_input(conn, r, face["id"] if face else None),
                        }
                        for r in rows
                    ]
                    return {"jobs": jobs}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"jobs": []}
        for t in types:  # a claim that is still waiting keeps offering its types
            offers[worker.id][t] = time.monotonic()
        await wake.wait(min(remaining, _POLL_SECONDS))


# ---------------------------------------------------------------- Lease calls


async def _own_running(conn: AsyncConnection, job_id: int, worker_id: int, token) -> bool:
    return (
        await conn.execute(
            text(
                "SELECT 1 FROM jobs WHERE id = :id AND worker_id = :w AND lease_token = :t"
                " AND status = 'running'"
            ),
            {"id": job_id, "w": worker_id, "t": token},
        )
    ).first() is not None


def _lease_lost() -> ApiError:
    return ApiError(409, "lease_lost", "the job belongs to somebody else now")


class Progress(Body):
    done: Annotated[int, Field(ge=0)]
    total: Annotated[int, Field(ge=0)]
    failed: Annotated[int, Field(ge=0)] | None = None


class HeartbeatBody(Body):
    lease_token: uuid.UUID
    progress: Progress | None = None


@router.post("/worker/jobs/{id}/heartbeat", operation_id="heartbeatJob", **role("worker"))
async def heartbeat_job_route(id: PathId, body: HeartbeatBody, worker: Worker, engine: Engine) -> dict:
    async with engine.begin() as conn:
        if not await _own_running(conn, id, worker.id, body.lease_token):
            raise _lease_lost()
        progress = None
        if body.progress is not None:
            progress = json.dumps(body.progress.model_dump(exclude_none=True))
        expires = (
            await conn.execute(
                text("SELECT heartbeat_job(:id, :t, CAST(:p AS jsonb))"),
                {"id": id, "t": body.lease_token, "p": progress},
            )
        ).scalar_one()
    if expires is None:
        raise _lease_lost()
    return {"lease_expires_at": iso(expires)}


class FailBody(Body):
    lease_token: uuid.UUID
    action: Literal["retry", "give_up", "release"]
    code: Annotated[str, Field(max_length=50)] = "worker_error"
    message: Annotated[str, Field(max_length=2000)] = ""


@router.post("/worker/jobs/{id}/fail", operation_id="failJob", status_code=204, **role("worker"))
async def fail_job_route(
    id: PathId, body: FailBody, worker: Worker, engine: Engine, settings: Config
) -> Response:
    token = body.lease_token
    async with engine.connect() as conn:
        owned = await _own_running(conn, id, worker.id, token)
    if not owned:
        raise _lease_lost()
    status = await fail_job(
        engine, id, token, body.code, body.message,
        retry=body.action == "retry", release=body.action == "release",
    )
    if status is None:
        raise _lease_lost()
    if status == "failed":  # failed for good: the frames of a video are not needed any more
        async with engine.connect() as conn:
            job = (
                await conn.execute(text("SELECT job_type, asset_id FROM jobs WHERE id = :id"), {"id": id})
            ).first()
        if job is not None and job.job_type == "detect_video_faces":
            await asyncio.to_thread(videofaces.delete_frames, settings.data_dir, job.asset_id)
    return Response(status_code=204)


# ---------------------------------------------------------------- Results


def _unit_vector(values: list[float], dims: int) -> list[float]:
    if len(values) != dims:
        raise ValueError(f"an embedding has {dims} numbers")
    if not all(math.isfinite(v) for v in values):
        raise ValueError("embedding numbers must be finite")
    norm = math.sqrt(sum(v * v for v in values))
    if abs(norm - 1.0) > 0.01:
        raise ValueError("an embedding must have length 1")
    return values


class FaceBox(Body):
    x: Annotated[float, Field(ge=0, le=1)]
    y: Annotated[float, Field(ge=0, le=1)]
    w: Annotated[float, Field(gt=0, le=1)]
    h: Annotated[float, Field(gt=0, le=1)]

    @model_validator(mode="after")
    def _inside(self):
        if self.x + self.w > 1.001 or self.y + self.h > 1.001:  # the database check allows 1.001
            raise ValueError("the box is outside the image")
        return self


class FoundFace(Body):
    box: FaceBox
    detection_score: Annotated[float, Field(ge=0, le=1)]
    embedding: list[float]

    @field_validator("embedding")
    @classmethod
    def _embedding(cls, v: list[float]) -> list[float]:
        return _unit_vector(v, 512)


class DetectFacesResult(Body):
    job_type: Literal["detect_faces"]
    model: ModelRef
    faces: Annotated[list[FoundFace], Field(max_length=300)]


class FoundVideoFace(Body):
    frame: Annotated[int, Field(ge=0)]
    track: Annotated[int, Field(ge=0, le=32767)]
    box: FaceBox
    detection_score: Annotated[float, Field(ge=0, le=1)]
    embedding: list[float]

    @field_validator("embedding")
    @classmethod
    def _embedding(cls, v: list[float]) -> list[float]:
        return _unit_vector(v, 512)


class DetectVideoFacesResult(Body):
    job_type: Literal["detect_video_faces"]
    model: ModelRef
    method: Annotated[str, Field(min_length=1, max_length=100)]
    frames_read: Annotated[int, Field(ge=0)]
    faces: Annotated[list[FoundVideoFace], Field(max_length=300)]


MAX_FACES_PER_TRACK = 3
MIN_TRACK_GAP_MS = 1000


def _check_video_result(result: DetectVideoFacesResult, frames: list[dict]) -> None:
    """The rules of `completeJob` for `detect_video_faces` that need the job's frames: 422 `validation_failed`."""
    by_track: dict[int, list[tuple[int, int]]] = {}
    for face in result.faces:
        if face.frame >= len(frames):
            raise ApiError(422, "validation_failed", "a face names a frame that is not in the job's input")
        by_track.setdefault(face.track, []).append((frames[face.frame]["ms"], face.frame))
    for seen in by_track.values():
        if len(seen) > MAX_FACES_PER_TRACK:
            raise ApiError(422, "validation_failed", f"more than {MAX_FACES_PER_TRACK} faces in one track")
        if len({frame for _, frame in seen}) < len(seen):
            raise ApiError(422, "validation_failed", "two faces of one frame in one track")
        times = sorted(ms for ms, _ in seen)
        if any(b - a < MIN_TRACK_GAP_MS for a, b in zip(times, times[1:], strict=False)):
            raise ApiError(422, "validation_failed", "two faces of one track less than a second apart")


class EmbeddingResult(Body):
    job_type: Literal["embed_image", "embed_text"]
    model: ModelRef
    embedding: list[float]

    @field_validator("embedding")
    @classmethod
    def _embedding(cls, v: list[float]) -> list[float]:
        return _unit_vector(v, 768)


class ClusterFacesResult(Body):
    job_type: Literal["cluster_faces"]
    model: ModelRef
    clusters: Annotated[
        list[Annotated[list[Id], Field(min_length=2, max_length=100_000)]], Field(max_length=100_000)
    ]

    @field_validator("clusters")
    @classmethod
    def _once(cls, v: list[list[int]]) -> list[list[int]]:
        seen: set[int] = set()
        for group in v:
            for face_id in group:
                if face_id in seen:
                    raise ValueError("a face is in two groups or twice in one")
                seen.add(face_id)
        return v


JobResult = Annotated[
    DetectFacesResult | DetectVideoFacesResult | EmbeddingResult | ClusterFacesResult,
    Field(discriminator="job_type"),
]


class CompleteBody(Body):
    lease_token: uuid.UUID
    result: JobResult


def _store():
    """The model-free storing functions of backend/ai (ai-pipeline-dev)."""
    try:
        return importlib.import_module("backend.ai.store")
    except ModuleNotFoundError as exc:
        raise ApiError(503, "unavailable", "storing AI results is not installed") from exc


@router.post("/worker/jobs/{id}/complete", operation_id="completeJob", status_code=204, **role("worker"))
async def complete_job(
    id: PathId, body: CompleteBody, worker: Worker, engine: Engine, settings: Config
) -> Response:
    token = body.lease_token
    result = body.result
    async with engine.connect() as conn:
        job = (
            await conn.execute(
                text(
                    "SELECT job_type, asset_id, payload, dedupe_key FROM jobs"
                    " WHERE id = :id AND worker_id = :w AND lease_token = :t"
                ),
                {"id": id, "w": worker.id, "t": token},
            )
        ).mappings().first()
    if job is None:
        raise _lease_lost()
    if result.job_type != job["job_type"]:
        raise ApiError(422, "validation_failed", "the result is for another job type")
    if isinstance(result, DetectVideoFacesResult):
        _check_video_result(result, (job["payload"] or {}).get("frames") or [])

    kind = _KIND_OF_JOB[result.job_type]
    async with engine.begin() as conn:
        state = (
            await conn.execute(text("SELECT finish_job(:id, :t)"), {"id": id, "t": token})
        ).scalar_one()
        if state == "lease_lost":
            raise _lease_lost()
        if state == "already_finished":
            return Response(status_code=204)
        model = await _active_model(conn, kind)
        if model is None or _ref(model) != result.model.model_dump():
            raise ApiError(  # raising rolls back finish_job: the worker releases the job
                409,
                "model_mismatch",
                f"the result is not from the active {kind} model",
                {"kind": kind, "active": _ref(model) if model else None},
            )
        store = _store()
        stored = None
        content_hash = b""
        try:
            if isinstance(result, DetectFacesResult):
                await store.store_detect_faces(
                    conn, job["asset_id"], model["id"], [f.model_dump() for f in result.faces]
                )
            elif isinstance(result, DetectVideoFacesResult):
                if not hasattr(store, "store_detect_video_faces"):
                    raise ApiError(503, "unavailable", "storing faces of videos is not installed")
                frames = job["payload"]["frames"]
                content_hash = bytes(
                    (await conn.execute(
                        text("SELECT content_hash FROM assets WHERE id = :a"), {"a": job["asset_id"]}
                    )).scalar_one()
                )

                async def crop(face_id: int, frame: int, box: tuple[float, float, float, float]) -> None:
                    # before the commit; a frame or disk that fails aborts the transaction (the job retries)
                    await asyncio.to_thread(
                        videofaces.write_face_crop, settings.data_dir, content_hash, job["asset_id"],
                        face_id, frames[frame]["ms"], box,
                    )

                stored = await store.store_detect_video_faces(
                    conn, job["asset_id"], model["id"], result.model_dump(), frames, crop=crop,
                )
            elif result.job_type == "embed_image":
                await store.store_embed_image(conn, job["asset_id"], model["id"], result.embedding)
            elif result.job_type == "embed_text":
                payload = job["payload"] or {}
                await store.store_embed_text(
                    conn, model["id"], payload.get("text") or job["dedupe_key"], result.embedding
                )
            else:
                await store.store_clusters(conn, model["id"], result.clusters)
        except store.ResultInvalid as exc:  # raising rolls back finish_job and everything stored
            raise ApiError(422, "validation_failed", str(exc)) from exc
    if isinstance(result, DetectVideoFacesResult):  # committed: the frames and the crops of removed faces go
        await asyncio.to_thread(_after_video_faces, settings.data_dir, job["asset_id"], content_hash, stored)
    return Response(status_code=204)


def _after_video_faces(data_dir, asset_id: int, content_hash: bytes, stored) -> None:
    """After the commit of `completeJob` for `detect_video_faces`: the crops of `stored.deleted_face_ids`
    and the job's frames folder go."""
    videofaces.delete_face_crops(data_dir, content_hash, getattr(stored, "deleted_face_ids", None) or [])
    videofaces.delete_frames(data_dir, asset_id)


# ---------------------------------------------------------------- Image and embeddings


@router.get("/worker/assets/{id}/image", operation_id="getWorkerImage", **role("worker"))
async def get_worker_image(id: PathId, worker: Worker, engine: Engine, settings: Config) -> Response:
    from backend.core.previews import preview_path

    async with engine.connect() as conn:
        allowed = (
            await conn.execute(
                text(
                    "SELECT 1 FROM jobs WHERE worker_id = :w AND asset_id = :a AND status = 'running'"
                    " AND job_type IN ('detect_faces', 'embed_image', 'describe_image', 'answer_question')"
                    " LIMIT 1"
                ),
                {"w": worker.id, "a": id},
            )
        ).first()
        if allowed is None:
            raise ApiError(403, "forbidden", "this worker holds no running job for that photo")
        asset = (
            await conn.execute(text("SELECT content_hash FROM assets WHERE id = :id"), {"id": id})
        ).first()
    if asset is None:
        raise ApiError(404, "not_found", "no such photo")
    path = preview_path(settings.data_dir, bytes(asset.content_hash), "preview")
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except FileNotFoundError:
        raise ApiError(404, "preview_not_ready", "the preview is not there") from None
    return Response(data, media_type="image/webp", headers={"Cache-Control": "no-store"})


@router.get("/worker/jobs/{id}/frames/{index}", operation_id="getWorkerVideoFrame", **role("worker"))
async def get_worker_video_frame(
    id: PathId, index: Annotated[int, FPath(ge=0, le=399)], worker: Worker, engine: Engine, settings: Config
) -> Response:
    async with engine.connect() as conn:
        job = (
            await conn.execute(
                text(
                    "SELECT asset_id, payload FROM jobs WHERE id = :id AND worker_id = :w"
                    " AND status = 'running' AND job_type = 'detect_video_faces'"
                ),
                {"id": id, "w": worker.id},
            )
        ).first()
    if job is None:
        raise ApiError(403, "forbidden", "this worker holds no running detect_video_faces job with that ID")
    frames = (job.payload or {}).get("frames") or []
    if index >= len(frames):
        raise ApiError(404, "not_found", "no such frame")
    path = videofaces.frame_path(settings.data_dir, job.asset_id, frames[index]["ms"])
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except OSError:
        raise ApiError(404, "not_found", "the frame is gone") from None
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


_RECORD = struct.Struct("<q512f")  # 2,056 bytes


def _pack(rows: list) -> bytes:
    return b"".join(_RECORD.pack(face_id, *vec) for face_id, vec in rows)


@router.get("/worker/face-embeddings", operation_id="getFaceEmbeddings", **role("worker"))
async def get_face_embeddings(
    worker: Worker,
    engine: Engine,
    after_id: Annotated[int, Query(ge=0, le=9_223_372_036_854_775_807)] = 0,
    limit: Annotated[int, Query(ge=1, le=5000)] = 2000,
) -> Response:
    async with engine.connect() as conn:
        allowed = (
            await conn.execute(
                text(
                    "SELECT 1 FROM jobs WHERE worker_id = :w AND status = 'running'"
                    " AND job_type = 'cluster_faces' LIMIT 1"
                ),
                {"w": worker.id},
            )
        ).first()
        if allowed is None:
            raise ApiError(403, "forbidden", "this worker holds no running grouping job")
        rows = (
            await conn.execute(
                text(
                    "SELECT f.id, f.embedding::real[] AS v FROM faces f JOIN assets a ON a.id = f.asset_id"
                    " JOIN ai_models m ON m.id = f.model_id AND m.kind = 'face' AND m.is_active"
                    " WHERE f.id > :after AND f.person_status IN ('none', 'suggested')"
                    f" AND f.video_ms IS NULL AND {visible_asset('a')} ORDER BY f.id LIMIT :lim"
                ),
                {"after": after_id, "lim": limit},
            )
        ).all()
    body = await asyncio.to_thread(_pack, [(r.id, r.v) for r in rows])
    return Response(body, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})
