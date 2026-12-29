"""Synthetic data for the AI tests: random unit vectors, small assets, faces and people. No photos."""

from __future__ import annotations

import math
import os
import random
import uuid

from sqlalchemy import text

from backend.ai.vectors import vector_literal

FACE_MODEL = ("local", "buffalo_l", "fp32-det640-1")
SEARCH_MODEL = ("local", "siglip2-base-patch16-224", "fp32-1")


def unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def rand_vec(seed: int, dims: int = 512) -> list[float]:
    rng = random.Random(seed)
    return unit([rng.gauss(0, 1) for _ in range(dims)])


def near(base: list[float], cos: float, seed: int) -> list[float]:
    """A unit vector whose cosine similarity with `base` is `cos`."""
    other = rand_vec(seed, len(base))
    dot = sum(a * b for a, b in zip(base, other, strict=True))
    orth = unit([b - dot * a for a, b in zip(base, other, strict=True)])
    s = math.sqrt(1 - cos * cos)
    return unit([cos * a + s * b for a, b in zip(base, orth, strict=True)])


def new_seed() -> int:
    return random.SystemRandom().randrange(1, 2**31)


async def face_model(conn) -> int:
    return (
        await conn.execute(
            text("SELECT use_ai_model('face', :p, :n, :v)"),
            dict(zip("pnv", FACE_MODEL, strict=True)),
        )
    ).scalar_one()


async def search_model(conn) -> int:
    return (
        await conn.execute(
            text("SELECT use_ai_model('embedding', :p, :n, :v)"),
            dict(zip("pnv", SEARCH_MODEL, strict=True)),
        )
    ).scalar_one()


async def make_user(conn) -> int:
    name = "u" + uuid.uuid4().hex[:10]
    return (
        await conn.execute(
            text(
                "INSERT INTO users (username, display_name, password_hash)"
                " VALUES (:n, :n, '$argon2id$test') RETURNING id"
            ),
            {"n": name},
        )
    ).scalar_one()


async def make_person(conn, user_id: int, name: str | None = None) -> int:
    return (
        await conn.execute(
            text("INSERT INTO persons (name, created_by) VALUES (:n, :u) RETURNING id"),
            {"n": name or "p" + uuid.uuid4().hex[:8], "u": user_id},
        )
    ).scalar_one()


async def _folder(conn, name: str | None) -> int:
    # Test photos sit in the root or a non-year folder of source 1: it takes everything (0021), so they stay visible.
    await conn.execute(
        text("UPDATE sources SET scope = 'everything', first_year = NULL"
             " WHERE id = 1 AND scope <> 'everything'")
    )
    root = (
        await conn.execute(text("SELECT id, relative_path FROM folders WHERE parent_id IS NULL"))
    ).one()
    if name is None:
        return root.id
    found = (
        await conn.execute(
            text("SELECT id FROM folders WHERE parent_id = :p AND name = :n"), {"p": root.id, "n": name}
        )
    ).scalar_one_or_none()
    if found:
        return found
    return (
        await conn.execute(
            text(
                "INSERT INTO folders (parent_id, parent_path, name) VALUES (:p, :pp, :n) RETURNING id"
            ),
            {"p": root.id, "pp": root.relative_path, "n": name},
        )
    ).scalar_one()


async def make_asset(conn, hidden: bool = False, video: bool = False) -> int:
    aid = (
        await conn.execute(
            text(
                "INSERT INTO assets (content_hash, byte_size, mime_type, asset_type)"
                " VALUES (:h, 5, :mt, :t) RETURNING id"
            ),
            {
                "h": os.urandom(32),
                "mt": "video/mp4" if video else "image/jpeg",
                "t": "video" if video else "image",
            },
        )
    ).scalar_one()
    folder = await _folder(conn, "[Originals]" if hidden else None)
    await conn.execute(
        text(
            "INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
            " SELECT :a, f.id, f.relative_path, :n, 5, 1 FROM folders f WHERE f.id = :f"
        ),
        {"a": aid, "f": folder, "n": f"t{uuid.uuid4().hex}.jpg"},
    )
    return aid


async def make_face(
    conn,
    asset_id: int,
    model_id: int,
    vec: list[float],
    *,
    box: tuple[float, float, float, float] = (0.1, 0.1, 0.2, 0.2),
    person_id: int | None = None,
    status: str = "none",
    user_id: int | None = None,
    score: float | None = None,
    video_ms: int | None = None,
    track: int = 0,
) -> int:
    """`status` confirmed/ignored needs `user_id`; suggested needs `person_id` (and `score`).
    A face on a video needs `video_ms` (and has `track`)."""
    face_id = (
        await conn.execute(
            text(
                "INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding,"
                " video_ms, video_track)"
                " VALUES (:a, :m, :x, :y, :w, :h, 0.9, CAST(CAST(:e AS text) AS vector), :vms,"
                " CASE WHEN CAST(:vms AS integer) IS NULL THEN NULL ELSE CAST(:vt AS smallint) END)"
                " RETURNING id"
            ),
            {"a": asset_id, "m": model_id, "e": vector_literal(vec), "vms": video_ms, "vt": track,
             **dict(zip("xywh", box, strict=True))},
        )
    ).scalar_one()
    if status != "none":
        await conn.execute(
            text(
                "UPDATE faces SET person_id = :p, person_status = :s, match_score = :sc,"
                " decided_by = :u, decided_at = CASE WHEN CAST(:u AS bigint) IS NULL THEN NULL ELSE now() END"
                " WHERE id = :f"
            ),
            {"f": face_id, "p": person_id, "s": status, "sc": score, "u": user_id},
        )
    return face_id


async def face_row(conn, face_id: int):
    return (
        await conn.execute(
            text(
                "SELECT id, asset_id, person_id, person_status, match_score, decided_by, revision,"
                " x, y, cluster_id, model_id, video_ms, video_track FROM faces WHERE id = :f"
            ),
            {"f": face_id},
        )
    ).mappings().first()


async def sample_faces(conn, user_id: int, person_id: int, vec: list[float], model_id: int) -> int:
    """A confirmed face of a person, on a photo of its own."""
    asset = await make_asset(conn)
    return await make_face(
        conn, asset, model_id, vec, person_id=person_id, status="confirmed", user_id=user_id
    )
