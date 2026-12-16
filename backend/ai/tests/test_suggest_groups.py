"""suggest_groups: the suggested name of a group. Synthetic vectors only.

The database is shared by the tests of a session, so every check reads its own groups and persons.
"""

import pytest
from sqlalchemy import text

from backend.ai import suggest
from backend.ai.store import store_clusters
from backend.ai.suggest import suggest_groups
from backend.ai.tests.helpers import (
    face_model,
    make_asset,
    make_face,
    make_person,
    make_user,
    near,
    new_seed,
    rand_vec,
    sample_faces,
)
from backend.core.jobs import JobContext, claim_jobs


@pytest.fixture
async def world(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        user = await make_user(conn)
        person = await make_person(conn, user)
        base = rand_vec(new_seed())
        confirmed = await sample_faces(conn, user, person, base, model)
    return {"model": model, "user": user, "person": person, "base": base, "confirmed": confirmed}


@pytest.fixture
def events(monkeypatch):
    sent = []

    async def fake(conn, event_type, data, **kw):
        sent.append((event_type, data))

    monkeypatch.setattr(suggest, "publish", fake)
    return sent


async def make_group(engine, w, cos=0.9, size=4, base=None):
    """A stored group of undecided faces around `base`; returns (cluster_id, face_ids)."""
    base = base or w["base"]
    async with engine.begin() as conn:
        faces = [
            await make_face(conn, await make_asset(conn), w["model"], near(base, cos, new_seed()))
            for _ in range(size)
        ]
        n = await store_clusters(conn, w["model"], [faces])
        assert n == 1
        cid = (await conn.execute(text("SELECT cluster_id FROM faces WHERE id = :f"), {"f": faces[0]})).scalar_one()
    return cid, faces


async def run(engine, settings):
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'suggest_groups'"))
        await conn.execute(text("SELECT enqueue_job('suggest_groups', 'library', NULL, '{}', NULL, NULL)"))
    (r,) = [x for x in await claim_jobs(engine, ["suggest_groups"], 5)]
    ctx = JobContext(job_id=r["id"], job_type=r["job_type"], asset_id=r["asset_id"], payload=r["payload"] or {},
                     settings=settings, engine=engine, lease_token=r["lease_token"], attempt=r["attempts"])
    await suggest_groups(ctx)
    assert ctx.finished


async def match(engine, cid):
    """(person_id, name, score) the group would show, or None: the person of a confirmed match face."""
    async with engine.connect() as conn:
        row = (await conn.execute(
            text("SELECT f.person_id, p.name, c.match_score FROM face_clusters c"
                 " JOIN faces f ON f.id = c.match_face_id AND f.person_status = 'confirmed'"
                 " JOIN persons p ON p.id = f.person_id WHERE c.id = :c"), {"c": cid})).first()
        raw = (await conn.execute(text("SELECT match_face_id FROM face_clusters WHERE id = :c"), {"c": cid})).scalar_one()
    return tuple(row) if row else (None if raw is None else "stale")


async def test_group_gets_the_person_and_event_once(engine, settings, world, events):
    w = world
    cid, _ = await make_group(engine, w)
    await run(engine, settings)
    person, _name, score = await match(engine, cid)
    assert person == w["person"] and score >= 0.5
    assert events and events[-1][0] == "face_cluster_suggestions.changed" and events[-1][1]["changed_count"] >= 1
    events.clear()
    await run(engine, settings)  # nothing changed: no event
    assert events == []


async def test_far_group_gets_nobody(engine, settings, world, events):
    cid, _ = await make_group(engine, world, base=rand_vec(new_seed()))  # no confirmed face near it
    await run(engine, settings)
    assert await match(engine, cid) is None


async def test_threshold_from_environment(engine, settings, world, events, monkeypatch):
    cid, _ = await make_group(engine, world, cos=0.55)
    monkeypatch.setenv("MM_FACE_MATCH_MIN", "0.99")
    await run(engine, settings)
    assert await match(engine, cid) is None
    monkeypatch.setenv("MM_FACE_MATCH_MIN", "0.3")
    await run(engine, settings)
    assert (await match(engine, cid))[0] == world["person"]


async def test_rename_and_merge_follow_without_a_run(engine, settings, world, events):
    w = world
    cid, _ = await make_group(engine, w)
    await run(engine, settings)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE persons SET name = 'Renamed' WHERE id = :p"), {"p": w["person"]})
    assert (await match(engine, cid))[:2] == (w["person"], "Renamed")
    async with engine.begin() as conn:  # a merge moves the confirmed faces to the surviving person
        target = await make_person(conn, w["user"], "Target")
        await conn.execute(text("SELECT merge_persons(:s, :t)"), {"s": w["person"], "t": target})
    assert (await match(engine, cid))[:2] == (target, "Target")
    events.clear()
    await run(engine, settings)  # the stored match face is still the best one
    assert events == []


async def test_removed_confirmation_clears_the_suggestion(engine, settings, world, events):
    w = world
    cid, _ = await make_group(engine, w)
    await run(engine, settings)
    assert (await match(engine, cid))[0] == w["person"]
    async with engine.begin() as conn:  # the person clears the confirmed face
        await conn.execute(text("UPDATE faces SET person_id = NULL, person_status = 'none', decided_by = NULL,"
                                " decided_at = NULL, match_score = NULL WHERE id = :f"), {"f": w["confirmed"]})
    assert await match(engine, cid) == "stale"  # the pointer is still there; reading shows nobody
    events.clear()
    await run(engine, settings)
    assert await match(engine, cid) is None
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT match_face_id FROM face_clusters WHERE id = :c"), {"c": cid})).scalar_one() is None
    assert events and events[-1][1]["changed_count"] >= 1


async def test_refused_person_is_left_out_for_the_next_best(engine, settings, world, events):
    w = world
    async with engine.begin() as conn:
        second = await make_person(conn, w["user"])
        await sample_faces(conn, w["user"], second, near(w["base"], 0.8, new_seed()), w["model"])
    cid, faces = await make_group(engine, w, cos=0.95, size=4)
    await run(engine, settings)
    assert (await match(engine, cid))[0] == w["person"]
    async with engine.begin() as conn:  # one refusal in four faces is a quarter
        await conn.execute(text("INSERT INTO face_rejections (face_id, person_id, decided_by) VALUES (:f, :p, :u)"),
                           {"f": faces[0], "p": w["person"], "u": w["user"]})
    await run(engine, settings)
    assert (await match(engine, cid))[0] == second


async def test_one_refusal_in_a_large_group_does_not_bar(engine, settings, world, events):
    w = world
    cid, faces = await make_group(engine, w, cos=0.95, size=9)
    async with engine.begin() as conn:
        await conn.execute(text("INSERT INTO face_rejections (face_id, person_id, decided_by) VALUES (:f, :p, :u)"),
                           {"f": faces[0], "p": w["person"], "u": w["user"]})
    await run(engine, settings)
    assert (await match(engine, cid))[0] == w["person"]


async def test_person_already_on_the_photo_is_left_out(engine, settings, world, events):
    w = world
    cid, faces = await make_group(engine, w, cos=0.95, size=2)
    async with engine.begin() as conn:  # the person is confirmed on another face of the photo of a group face
        asset = (await conn.execute(text("SELECT asset_id FROM faces WHERE id = :f"), {"f": faces[0]})).scalar_one()
        await make_face(conn, asset, w["model"], rand_vec(new_seed()), box=(0.6, 0.6, 0.2, 0.2),
                        person_id=w["person"], status="confirmed", user_id=w["user"])
    await run(engine, settings)
    assert await match(engine, cid) is None  # one of two faces is barred: more than a quarter


async def test_regrouping_starts_without_a_suggestion_and_queues_the_job(engine, settings, world, events):
    w = world
    cid, faces = await make_group(engine, w)
    await run(engine, settings)
    assert (await match(engine, cid))[0] == w["person"]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'suggest_groups'"))
        n = await store_clusters(conn, w["model"], [faces[:2], faces[2:]])
        assert n == 2
        ids = set((await conn.execute(text("SELECT cluster_id FROM faces WHERE id = ANY(:f)"), {"f": faces})).scalars())
        assert cid not in ids and len(ids) == 2
        assert (await conn.execute(text("SELECT count(*) FROM face_clusters WHERE id = ANY(:i)"
                                        " AND match_face_id IS NOT NULL"), {"i": list(ids)})).scalar_one() == 0
        live = (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'suggest_groups'"
                                        " AND dedupe_key = 'library' AND status = 'queued'"))).scalar_one()
        assert live == 1
    await run(engine, settings)
    for new in ids:
        assert (await match(engine, new))[0] == w["person"]
