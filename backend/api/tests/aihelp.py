"""Synthetic data for the AI tests: photos, a fake preview, models, faces, a fake result store."""

import math
import os
import sys
import types
from datetime import datetime

from sqlalchemy import text

from backend.api.tests.test_assets import asset, folder
from backend.core.previews import preview_path

FACE_MODEL = ("local", "buffalo_l", "fp32-det640-1")
EMBED_MODEL = ("local", "siglip2-base-patch16-224", "fp32-1")


def unit(dims: int, *parts: tuple[int, float]) -> list[float]:
    """A unit vector with the given (index, weight) components."""
    v = [0.0] * dims
    for i, w in parts:
        v[i] = w
    norm = math.sqrt(sum(x * x for x in v))
    return [x / norm for x in v]


def lit(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.9g}" for x in v) + "]"


async def wipe(engine) -> None:
    """Remove every AI row (a human decision cannot be deleted through the normal triggers)."""
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL session_replication_role = replica"))
        for table in ("face_rejections", "ai_facts", "faces", "face_clusters", "persons",
                      "asset_embeddings", "query_embeddings", "workers"):
            await conn.execute(text(f"DELETE FROM {table}"))
        await conn.execute(text("DELETE FROM jobs"))
        await conn.execute(text("UPDATE ai_models SET is_active = false"))
        await conn.execute(text("DELETE FROM ai_models"))
        await conn.execute(text("DELETE FROM audit_log WHERE entity_type IN ('worker','person','face','face_cluster')"))


async def make_folder(engine, name="AiTest") -> int:
    async with engine.begin() as conn:
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        existing = (
            await conn.execute(text("SELECT id FROM folders WHERE parent_id = :r AND name = :n"), {"r": root, "n": name})
        ).scalar_one_or_none()
        return existing or await folder(conn, root, name)


async def make_asset(engine, name, *, folder_id=None, taken=datetime(2012, 6, 1, 10, 0), in_originals=False,
                     with_preview=None, settings=None) -> int:
    folder_id = folder_id or await make_folder(engine)
    async with engine.begin() as conn:
        if in_originals:
            parent = await folder(conn, folder_id, f"o{os.urandom(3).hex()}")
            folder_id = await folder(conn, parent, "[Originals]")
        aid, h = await asset(conn, folder_id, f"{os.urandom(3).hex()}-{name}", taken)
    if with_preview is not None:
        await write_preview(engine, settings, aid, with_preview)
    return aid


async def write_preview(engine, settings, asset_id, size=(400, 300)) -> None:
    from PIL import Image

    async with engine.connect() as conn:
        digest = (await conn.execute(text("SELECT content_hash FROM assets WHERE id = :i"), {"i": asset_id})).scalar_one()
    path = preview_path(settings.data_dir, bytes(digest), "preview")
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (200, 120, 40)).save(path, "WEBP")


async def make_model(engine, kind, ref, active=True) -> int:
    provider, name, version = ref
    async with engine.begin() as conn:
        return (
            await conn.execute(
                text("INSERT INTO ai_models (kind, provider, name, version, is_active) VALUES (:k, :p, :n, :v, :a)"
                     " RETURNING id"),
                {"k": kind, "p": provider, "n": name, "v": version, "a": active},
            )
        ).scalar_one()


async def make_person(engine, name, user_id) -> int:
    async with engine.begin() as conn:
        return (
            await conn.execute(text("INSERT INTO persons (name, created_by) VALUES (:n, :u) RETURNING id"),
                               {"n": name, "u": user_id})
        ).scalar_one()


async def make_face(engine, asset_id, model_id, vec, *, box=(0.2, 0.2, 0.3, 0.3), score=0.9, person=None,
                    status="none", match=None, cluster=None, user_id=None) -> int:
    async with engine.begin() as conn:
        return (
            await conn.execute(
                text(
                    "INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, person_id,"
                    " person_status, match_score, cluster_id, decided_by, decided_at)"
                    " VALUES (:a, :m, :x, :y, :w, :h, :s, CAST(:e AS vector), :p, :st, :ms, :c, :u,"
                    " CASE WHEN CAST(:u AS bigint) IS NULL THEN NULL ELSE now() END) RETURNING id"
                ),
                {"a": asset_id, "m": model_id, "x": box[0], "y": box[1], "w": box[2], "h": box[3], "s": score,
                 "e": lit(vec), "p": person, "st": status, "ms": match, "c": cluster, "u": user_id},
            )
        ).scalar_one()


async def make_cluster(engine, model_id) -> int:
    async with engine.begin() as conn:
        return (await conn.execute(text("INSERT INTO face_clusters (model_id) VALUES (:m) RETURNING id"),
                                   {"m": model_id})).scalar_one()


class FakeStore(types.ModuleType):
    """Stands in for backend.ai.store (same names and signatures): records the calls the API makes."""

    class ResultInvalid(Exception):  # noqa: N818
        pass

    def __init__(self):
        super().__init__("backend.ai.store")
        self.calls = []
        self.fail = False
        self.deleted_face_ids = []

    async def store_detect_faces(self, conn, asset_id, model_id, faces):
        if self.fail:
            raise self.ResultInvalid("bad faces")
        self.calls.append(("faces", asset_id, model_id, len(faces)))

    async def store_detect_video_faces(self, conn, asset_id, model_id, result, frames, crop=None):
        if self.fail:
            raise self.ResultInvalid("bad video faces")
        self.calls.append(("video_faces", asset_id, model_id, len(result["faces"]), len(frames),
                           result["method"], result["frames_read"]))
        for i, f in enumerate(result["faces"]):
            if crop is not None:
                await crop(9000 + i, f["frame"], (f["box"]["x"], f["box"]["y"], f["box"]["w"], f["box"]["h"]))
        return types.SimpleNamespace(deleted_face_ids=list(self.deleted_face_ids))

    async def store_embed_image(self, conn, asset_id, model_id, embedding):
        self.calls.append(("image", asset_id, model_id, len(embedding)))

    async def store_embed_text(self, conn, model_id, query_key, embedding):
        self.calls.append(("query", model_id, query_key, len(embedding)))

    async def store_clusters(self, conn, model_id, clusters):
        self.calls.append(("clusters", model_id, [len(c) for c in clusters]))
        return len(clusters)


def install_fake_store(monkeypatch) -> FakeStore:
    fake = FakeStore()
    monkeypatch.setitem(sys.modules, "backend.ai.store", fake)
    return fake
