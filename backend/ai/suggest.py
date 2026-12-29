"""`suggest_people` (docs/architecture.md, "AI worker", "Suggestions"). Runs on the NAS, no model packages.

Writes only faces with `decided_by IS NULL`, of the active face model, never on hidden photos. A
person's decision always wins: the triggers of the `faces` table refuse to change one, and every
update here also says `decided_by IS NULL`.

Vector queries use the index expressions of migrations 0006 and 0013 (`embedding::halfvec(512)` with
the predicates `person_status = 'confirmed'` and `decided_by IS NULL`).
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.ai.store import hidden_sql
from backend.core.db import is_retryable, sqlstate
from backend.core.events import publish, publish_asset_changes
from backend.core.jobs import JobContext, JobError

log = logging.getLogger(__name__)

DEFAULT_MATCH_MIN = 0.50
DEFAULT_VIDEO_MATCH_MIN = 0.55
ASSET_NEIGHBOURS = 20
PERSON_SOURCE_BATCH = 500  # confirmed faces of a person read per round; all of them are used
PERSON_NEIGHBOURS = 50
_SCORE_EPS = 1e-5


def match_min() -> float:
    """`MM_FACE_MATCH_MIN`: cosine similarity needed for a suggestion."""
    raw = os.environ.get("MM_FACE_MATCH_MIN")
    try:
        value = float(raw) if raw else DEFAULT_MATCH_MIN
    except ValueError:
        return DEFAULT_MATCH_MIN
    return value if -1.0 <= value <= 1.0 else DEFAULT_MATCH_MIN


def video_match_min() -> float:
    """`MM_VIDEO_FACE_MATCH_MIN`: cosine similarity needed for a suggestion on a face of a video."""
    raw = os.environ.get("MM_VIDEO_FACE_MATCH_MIN")
    try:
        value = float(raw) if raw else DEFAULT_VIDEO_MATCH_MIN
    except ValueError:
        return DEFAULT_VIDEO_MATCH_MIN
    return value if -1.0 <= value <= 1.0 else DEFAULT_VIDEO_MATCH_MIN


@dataclass
class Outcome:
    persons: set[int] = field(default_factory=set)  # people whose suggestions changed
    assets: set[int] = field(default_factory=set)  # photos with a changed face

    @property
    def changed(self) -> bool:
        return bool(self.persons or self.assets)


async def _prepare(conn: AsyncConnection) -> None:
    await conn.execute(text("SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true)"))
    await conn.execute(text("SELECT set_config('hnsw.ef_search', '100', true)"))


async def active_face_model(conn: AsyncConnection) -> int | None:
    return (
        await conn.execute(text("SELECT id FROM ai_models WHERE kind = 'face' AND is_active"))
    ).scalar_one_or_none()


async def _set_suggestion(
    conn: AsyncConnection, face_id: int, person_id: int | None, score: float | None
) -> None:
    await conn.execute(
        text(
            "UPDATE faces SET person_id = :p, match_score = :s,"
            " person_status = CASE WHEN CAST(:p AS bigint) IS NULL THEN 'none' ELSE 'suggested' END"
            " WHERE id = :f AND decided_by IS NULL"
        ),
        {"f": face_id, "p": person_id, "s": score},
    )


# ------------------------------------------------------------------ one photo


_NEAREST_CONFIRMED_SQL = """SELECT person_id, max(sim) AS sim FROM (
         SELECT person_id,
                1 - (embedding::halfvec(512) <=> CAST(CAST(:q AS text) AS halfvec(512))) AS sim
         FROM faces WHERE person_status = 'confirmed' AND model_id = :m{photo_only}
         ORDER BY embedding::halfvec(512) <=> CAST(CAST(:q AS text) AS halfvec(512))
         LIMIT :n) near
       GROUP BY person_id"""
# A photo face is compared with confirmed photo faces only (photos keep their behaviour); a face of a
# video with every confirmed face, photos and videos ("Faces in videos", Suggestions).
_NEAREST_CONFIRMED = text(_NEAREST_CONFIRMED_SQL.format(photo_only=" AND video_ms IS NULL"))
_NEAREST_CONFIRMED_ANY = text(_NEAREST_CONFIRMED_SQL.format(photo_only=""))


async def suggest_for_asset(conn: AsyncConnection, asset_id: int) -> Outcome:
    out = Outcome()
    model = await active_face_model(conn)
    if model is None:
        return out
    hidden = (await conn.execute(text("SELECT " + hidden_sql(":a")), {"a": asset_id})).scalar_one()
    if hidden:
        return out
    is_video = (
        await conn.execute(text("SELECT asset_type = 'video' FROM assets WHERE id = :a"), {"a": asset_id})
    ).scalar_one_or_none() is True
    await _prepare(conn)
    threshold = video_match_min() if is_video else match_min()

    faces = (
        (
            await conn.execute(
                text(
                    "SELECT id, embedding::text AS emb, person_id, match_score FROM faces"
                    " WHERE asset_id = :a AND decided_by IS NULL AND model_id = :m ORDER BY id FOR UPDATE"
                ),
                {"a": asset_id, "m": model},
            )
        )
        .mappings()
        .all()
    )
    if not faces:
        return out
    # A photo: a person confirmed on it is not suggested again. A video: one person may be on several
    # of its faces (the worker could not join their tracks); only a person removed from the video is
    # barred, as the database demands (faces_check_person).
    if is_video:
        on_photo = set(
            (
                await conn.execute(
                    text("SELECT person_id FROM video_people WHERE asset_id = :a AND status = 'removed'"),
                    {"a": asset_id},
                )
            ).scalars()
        )
    else:
        on_photo = set(
            (
                await conn.execute(
                    text("SELECT person_id FROM faces WHERE asset_id = :a AND person_status = 'confirmed'"),
                    {"a": asset_id},
                )
            ).scalars()
        )
    nearest = _NEAREST_CONFIRMED_ANY if is_video else _NEAREST_CONFIRMED
    rejected: set[tuple[int, int]] = {
        (r[0], r[1])
        for r in await conn.execute(
            text("SELECT face_id, person_id FROM face_rejections WHERE face_id = ANY(:ids)"),
            {"ids": [f["id"] for f in faces]},
        )
    }

    candidates: list[tuple[float, int, int]] = []  # (similarity, face id, person id)
    for f in faces:
        near = await conn.execute(nearest, {"q": f["emb"], "m": model, "n": ASSET_NEIGHBOURS})
        for person_id, sim in near:
            if sim >= threshold and person_id not in on_photo and (f["id"], person_id) not in rejected:
                candidates.append((float(sim), f["id"], person_id))

    chosen: dict[int, tuple[int, float]] = {}  # face id -> (person id, score); higher score first
    used_people: set[int] = set()
    for sim, face_id, person_id in sorted(candidates, key=lambda c: (-c[0], c[1], c[2])):
        if face_id in chosen or (person_id in used_people and not is_video):
            continue
        chosen[face_id] = (person_id, sim)
        used_people.add(person_id)

    for f in faces:
        new = chosen.get(f["id"])
        old_person, old_score = f["person_id"], f["match_score"]
        if new is None:
            if old_person is None:
                continue
            await _set_suggestion(conn, f["id"], None, None)
            out.persons.add(old_person)
        else:
            if old_person == new[0] and old_score is not None and abs(old_score - new[1]) < _SCORE_EPS:
                continue
            await _set_suggestion(conn, f["id"], new[0], new[1])
            out.persons.add(new[0])
            if old_person is not None:
                out.persons.add(old_person)
        out.assets.add(asset_id)
    return out


# ------------------------------------------------------------------ one person


_NEAREST_UNDECIDED_SQL = """SELECT id, asset_id, 1 - d AS sim FROM (
         SELECT id, asset_id, embedding::halfvec(512) <=> CAST(CAST(:q AS text) AS halfvec(512)) AS d
         FROM faces WHERE decided_by IS NULL AND model_id = :m AND video_ms IS {kind}
         ORDER BY embedding::halfvec(512) <=> CAST(CAST(:q AS text) AS halfvec(512))
         LIMIT :n) near"""
_NEAREST_UNDECIDED = text(_NEAREST_UNDECIDED_SQL.format(kind="NULL"))  # photo faces
_NEAREST_UNDECIDED_VIDEO = text(_NEAREST_UNDECIDED_SQL.format(kind="NOT NULL"))  # faces of videos


async def surviving_person(conn: AsyncConnection, person_id: int) -> int | None:
    """Follow `merged_into_id`. None if the person does not exist."""
    current = person_id
    for _ in range(20):
        row = (
            await conn.execute(
                text("SELECT merged_into_id FROM persons WHERE id = :p"), {"p": current}
            )
        ).first()
        if row is None:
            return None
        if row[0] is None:
            return current
        current = row[0]
    return None


async def suggest_for_person(conn: AsyncConnection, person_id: int) -> Outcome:
    out = Outcome()
    model = await active_face_model(conn)
    pid = await surviving_person(conn, person_id)
    if model is None or pid is None:
        return out
    await _prepare(conn)
    threshold = match_min()
    video_threshold = video_match_min()
    any_video = bool(
        (
            await conn.execute(
                text("SELECT EXISTS (SELECT 1 FROM faces WHERE video_ms IS NOT NULL AND decided_by IS NULL"
                     " AND model_id = :m)"),
                {"m": model},
            )
        ).scalar_one()
    )

    # Lock order: this job locks no face while it reads (one vector query per confirmed face of the
    # person, in batches). Decisions lock faces `ORDER BY id`, so all faces that may change are locked
    # here in one statement in that order, then everything is read again from the current state (READ
    # COMMITTED) and only locked faces are changed: a person's decision made meanwhile always wins and
    # nothing can deadlock. Every confirmed face of the person is a source, not only the newest ones:
    # an unnamed face may be close only to an old one.
    best: dict[int, tuple[float, int]] = {}  # face id -> (similarity, asset id)
    last_id = 0
    while True:
        sources = (
            await conn.execute(
                text(
                    "SELECT id, embedding::text AS emb, video_ms IS NOT NULL AS from_video FROM faces"
                    " WHERE person_id = :p"
                    " AND person_status = 'confirmed' AND model_id = :m AND id > :after ORDER BY id LIMIT :n"
                ),
                {"p": pid, "m": model, "after": last_id, "n": PERSON_SOURCE_BATCH},
            )
        ).all()
        if not sources:
            break
        last_id = sources[-1][0]
        for _sid, emb, from_video in sources:
            # Photo faces: only photo sources, as before. Faces of videos: every source, a higher cut-off.
            if not from_video:
                for face_id, asset_id, sim in await conn.execute(
                    _NEAREST_UNDECIDED, {"q": emb, "m": model, "n": PERSON_NEIGHBOURS}
                ):
                    if sim >= threshold and (face_id not in best or sim > best[face_id][0]):
                        best[face_id] = (float(sim), asset_id)
            if any_video:
                for face_id, asset_id, sim in await conn.execute(
                    _NEAREST_UNDECIDED_VIDEO, {"q": emb, "m": model, "n": PERSON_NEIGHBOURS}
                ):
                    if sim >= video_threshold and (face_id not in best or sim > best[face_id][0]):
                        best[face_id] = (float(sim), asset_id)
    assets_of_best = list({a for _s, a in best.values()})
    # Every face this run may change, locked in one statement in ID order (as decisions do): the
    # suggestions a confirmation has made pointless, the candidates, and this person's suggestions on
    # the candidates' photos. Faces a person decided meanwhile (decided_by set) are not returned.
    locked = set(
        (
            await conn.execute(
                text(
                    "SELECT f.id FROM faces f WHERE f.decided_by IS NULL AND ("  # noqa: S608
                    " f.id = ANY(CAST(:best AS bigint[]))"
                    " OR (f.person_id = :p AND f.person_status = 'suggested' AND f.video_ms IS NULL AND ("
                    "   f.asset_id = ANY(CAST(:assets AS bigint[]))"
                    "   OR EXISTS (SELECT 1 FROM faces c WHERE c.asset_id = f.asset_id AND c.person_id = :p"
                    "              AND c.person_status = 'confirmed'))))"
                    " ORDER BY f.id FOR UPDATE OF f"
                ),
                {"best": list(best), "assets": assets_of_best, "p": pid},
            )
        ).scalars()
    )
    if not locked:
        return out
    lock_list = sorted(locked)

    # Suggestions that a confirmation on the same photo has made pointless (state read after the lock).
    cleared = (
        await conn.execute(
            text(
                "UPDATE faces f SET person_id = NULL, person_status = 'none', match_score = NULL"
                " WHERE f.id = ANY(CAST(:locked AS bigint[]))"
                " AND f.person_id = :p AND f.person_status = 'suggested' AND f.decided_by IS NULL"
                " AND f.video_ms IS NULL AND EXISTS (SELECT 1 FROM faces c"
                "             WHERE c.asset_id = f.asset_id AND c.person_id = :p"
                "             AND c.person_status = 'confirmed') RETURNING f.asset_id"
            ),
            {"p": pid, "locked": lock_list},
        )
    ).scalars().all()
    if cleared:
        out.persons.add(pid)
        out.assets.update(cleared)
    if not best:
        return out

    ids = [i for i in best if i in locked]
    state = {
        r["id"]: r
        for r in (
            await conn.execute(
                text(
                    "SELECT f.id, f.asset_id, f.person_id, f.match_score, f.video_ms IS NOT NULL AS is_video"  # noqa: S608
                    " FROM faces f"
                    " WHERE f.id = ANY(:ids) AND f.decided_by IS NULL AND f.model_id = :m"
                    " AND NOT " + hidden_sql("f.asset_id")
                ),
                {"ids": ids, "m": model},
            )
        ).mappings()
    }
    asset_ids = list({r["asset_id"] for r in state.values()})
    confirmed_assets = set(
        (
            await conn.execute(
                text(
                    "SELECT DISTINCT asset_id FROM faces WHERE person_id = :p"
                    " AND person_status = 'confirmed' AND asset_id = ANY(:a)"
                ),
                {"p": pid, "a": asset_ids},
            )
        ).scalars()
    )
    rejected = set(
        (
            await conn.execute(
                text("SELECT face_id FROM face_rejections WHERE person_id = :p AND face_id = ANY(:ids)"),
                {"p": pid, "ids": list(state)},
            )
        ).scalars()
    )
    # Videos where this person was removed: never suggested there (the database refuses it too).
    removed_in = set(
        (
            await conn.execute(
                text("SELECT asset_id FROM video_people WHERE person_id = :p AND status = 'removed'"
                     " AND asset_id = ANY(:a)"),
                {"p": pid, "a": asset_ids},
            )
        ).scalars()
    )
    # This person's suggestions that already sit on those photos, on other (locked) faces.
    existing = {
        (r["asset_id"], r["id"]): r["match_score"]
        for r in (
            await conn.execute(
                text(
                    "SELECT id, asset_id, match_score FROM faces WHERE person_id = :p"
                    " AND person_status = 'suggested' AND decided_by IS NULL AND video_ms IS NULL"
                    " AND asset_id = ANY(:a) AND id = ANY(CAST(:locked AS bigint[]))"
                ),
                {"p": pid, "a": asset_ids, "locked": lock_list},
            )
        ).mappings()
    }

    taken_assets: set[int] = set()
    for face_id, (sim, _asset) in sorted(best.items(), key=lambda kv: (-kv[1][0], kv[0])):
        row = state.get(face_id)
        if row is None or face_id in rejected:
            continue
        asset_id = row["asset_id"]
        if row["is_video"]:
            # Faces of one video: the same person may be suggested on several (and may be confirmed on
            # another); only a removal bars it.
            if asset_id in removed_in:
                continue
            if row["person_id"] not in (None, pid) and (row["match_score"] or 0.0) >= sim:
                continue
            if (
                row["person_id"] == pid
                and row["match_score"] is not None
                and abs(row["match_score"] - sim) < _SCORE_EPS
            ):
                continue
            await _set_suggestion(conn, face_id, pid, sim)
            out.persons.add(pid)
            out.assets.add(asset_id)
            if row["person_id"] not in (None, pid):
                out.persons.add(row["person_id"])
            continue
        if asset_id in confirmed_assets or asset_id in taken_assets:
            continue
        if row["person_id"] not in (None, pid) and (row["match_score"] or 0.0) >= sim:
            continue  # another person's suggestion is at least as good
        others = [(fid, sc) for (a, fid), sc in existing.items() if a == asset_id and fid != face_id]
        if any((sc or 0.0) >= sim for _, sc in others):
            continue  # this person is suggested at least as strongly on another face of the photo
        for fid, _ in others:
            await _set_suggestion(conn, fid, None, None)
        if (
            row["person_id"] == pid
            and row["match_score"] is not None
            and abs(row["match_score"] - sim) < _SCORE_EPS
        ):
            taken_assets.add(asset_id)
            continue
        await _set_suggestion(conn, face_id, pid, sim)
        taken_assets.add(asset_id)
        out.persons.add(pid)
        out.assets.add(asset_id)
        if row["person_id"] not in (None, pid):
            out.persons.add(row["person_id"])
    return out


# ------------------------------------------------------------------ job handler


async def publish_outcome(conn: AsyncConnection, out: Outcome, *, asset_job: bool) -> None:
    for person_id in sorted(out.persons):
        await publish(conn, "person.changed", {"person_id": person_id, "merged_into_id": None})
    if asset_job and out.assets:
        await publish_asset_changes(conn, sorted(out.assets), ["faces"])


async def _finish_last_retrying(
    ctx: JobContext, work: Callable[[AsyncConnection], Awaitable[None]], *, tries: int = 4
) -> None:
    """`ctx.finish_last()` around `work`; if the database cancels the transaction (deadlock 40P01,
    serialization failure 40001) it is rolled back (nothing stored, job not finished) and run again
    at once, a few times. `work` builds its state anew each try. `LeaseLost` and other errors pass."""
    for attempt in range(1, tries + 1):
        try:
            async with ctx.finish_last() as conn:
                await work(conn)
            return
        except Exception as exc:
            if ctx.finished or attempt >= tries or not is_retryable(exc):
                raise
            log.warning(
                "%s cancelled (SQLSTATE %s); try %d of %d", ctx.job_type, sqlstate(exc), attempt + 1, tries
            )
            await asyncio.sleep(random.uniform(0.02, 0.12) * attempt)


async def suggest_people(ctx: JobContext) -> None:
    """Handler of the NAS runner: `asset:<id>` jobs carry `asset_id`, `person:<id>` jobs `person_id`.

    `finish_last`: the job row is locked last, after the faces, as decisions do (faces, then the job
    they enqueue). Also when there is nothing to do: the early returns end the block, which finishes
    the job. A decision that queued the same job meanwhile has set `rerun`, so the job runs again."""
    person_id = (ctx.payload or {}).get("person_id")
    if ctx.asset_id is None and not isinstance(person_id, int):
        raise JobError("bad_payload", "suggest_people needs an asset or a person", retry=False)

    async def work(conn: AsyncConnection) -> None:
        if ctx.asset_id is not None:
            out = await suggest_for_asset(conn, ctx.asset_id)
        else:
            out = await suggest_for_person(conn, person_id)
        await publish_outcome(conn, out, asset_job=ctx.asset_id is not None)

    await _finish_last_retrying(ctx, work)


async def suggest_groups(ctx: JobContext) -> None:
    """`suggest_groups` (`library`): compare every group with the confirmed faces (migration 0014).

    The comparison reads without row locks; the function writes the changed groups in one UPDATE at
    its end, so a group row is locked only from then until the commit (milliseconds)."""

    async def work(conn: AsyncConnection) -> None:
        changed = (
            await conn.execute(
                text("SELECT suggest_face_clusters(CAST(:p AS real))"), {"p": match_min()}
            )
        ).scalar_one()
        if changed > 0:
            await publish(conn, "face_cluster_suggestions.changed", {"changed_count": changed})

    await _finish_last_retrying(ctx, work)
