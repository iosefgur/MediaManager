"""suggest_people: by photo and by person. Synthetic vectors only."""

import pytest
from sqlalchemy import text

from backend.ai.suggest import (
    _NEAREST_CONFIRMED,
    _NEAREST_UNDECIDED,
    match_min,
    suggest_for_asset,
    suggest_for_person,
    suggest_people,
)
from backend.ai.tests.helpers import (
    face_model,
    face_row,
    make_asset,
    make_face,
    make_person,
    make_user,
    near,
    new_seed,
    rand_vec,
    sample_faces,
)
from backend.ai.vectors import vector_literal
from backend.core.jobs import JobContext, claim_jobs, enqueue


@pytest.fixture
async def world(engine):
    """A model, a user and a person with one confirmed face (`base` is its vector)."""
    async with engine.begin() as conn:
        model = await face_model(conn)
        user = await make_user(conn)
        person = await make_person(conn, user)
        base = rand_vec(new_seed())
        confirmed = await sample_faces(conn, user, person, base, model)
    return {"model": model, "user": user, "person": person, "base": base, "confirmed": confirmed}


def test_threshold_from_environment(monkeypatch):
    monkeypatch.delenv("MM_FACE_MATCH_MIN", raising=False)
    assert match_min() == 0.5
    monkeypatch.setenv("MM_FACE_MATCH_MIN", "0.62")
    assert match_min() == 0.62
    monkeypatch.setenv("MM_FACE_MATCH_MIN", "nonsense")
    assert match_min() == 0.5


async def test_asset_suggests_best_person(engine, world):
    async with engine.begin() as conn:
        w = world
        asset = await make_asset(conn)
        close = await make_face(conn, asset, w["model"], near(w["base"], 0.9, new_seed()))
        far = await make_face(conn, asset, w["model"], rand_vec(new_seed()), box=(0.6, 0.6, 0.2, 0.2))
        out = await suggest_for_asset(conn, asset)
        r = await face_row(conn, close)
        assert (r["person_id"], r["person_status"]) == (w["person"], "suggested")
        assert r["match_score"] == pytest.approx(0.9, abs=0.01)
        assert (await face_row(conn, far))["person_status"] == "none"
        assert out.persons == {w["person"]} and out.assets == {asset}

        again = await suggest_for_asset(conn, asset)  # nothing new: nothing changes, no events
        assert not again.changed


async def test_threshold_applies(engine, world, monkeypatch):
    async with engine.begin() as conn:
        w = world
        asset = await make_asset(conn)
        weak = await make_face(conn, asset, w["model"], near(w["base"], 0.4, new_seed()))
        await suggest_for_asset(conn, asset)
        assert (await face_row(conn, weak))["person_status"] == "none"
        monkeypatch.setenv("MM_FACE_MATCH_MIN", "0.3")
        await suggest_for_asset(conn, asset)
        assert (await face_row(conn, weak))["person_status"] == "suggested"


async def test_old_suggestion_is_withdrawn(engine, world):
    async with engine.begin() as conn:
        w = world
        asset = await make_asset(conn)
        f = await make_face(conn, asset, w["model"], rand_vec(new_seed()),
                            person_id=w["person"], status="suggested", score=0.8)
        out = await suggest_for_asset(conn, asset)
        r = await face_row(conn, f)
        assert (r["person_id"], r["person_status"], r["match_score"]) == (None, "none", None)
        assert out.persons == {w["person"]}


async def test_rejected_and_present_people_are_left_out(engine, world):
    async with engine.begin() as conn:
        w = world
        asset = await make_asset(conn)
        rejected = await make_face(conn, asset, w["model"], near(w["base"], 0.9, new_seed()))
        await conn.execute(
            text("INSERT INTO face_rejections (face_id, person_id, decided_by) VALUES (:f, :p, :u)"),
            {"f": rejected, "p": w["person"], "u": w["user"]},
        )
        await suggest_for_asset(conn, asset)
        assert (await face_row(conn, rejected))["person_status"] == "none"

        asset2 = await make_asset(conn)  # the person is already confirmed on this photo
        await make_face(conn, asset2, w["model"], near(w["base"], 0.95, new_seed()), box=(0.0, 0.0, 0.2, 0.2),
                        person_id=w["person"], status="confirmed", user_id=w["user"])
        other = await make_face(conn, asset2, w["model"], near(w["base"], 0.9, new_seed()), box=(0.5, 0.5, 0.2, 0.2))
        await suggest_for_asset(conn, asset2)
        assert (await face_row(conn, other))["person_status"] == "none"


async def test_two_faces_never_get_one_person(engine, world):
    async with engine.begin() as conn:
        w = world
        asset = await make_asset(conn)
        better = await make_face(conn, asset, w["model"], near(w["base"], 0.95, new_seed()))
        worse = await make_face(conn, asset, w["model"], near(w["base"], 0.8, new_seed()), box=(0.6, 0.6, 0.2, 0.2))
        await suggest_for_asset(conn, asset)
        assert (await face_row(conn, better))["person_id"] == w["person"]
        assert (await face_row(conn, worse))["person_id"] is None

        # the second face goes to the next person if there is one
        user2 = w["user"]
        p2 = await make_person(conn, user2)
        await sample_faces(conn, user2, p2, near(w["base"], 0.7, new_seed()), w["model"])
        await suggest_for_asset(conn, asset)
        assert (await face_row(conn, worse))["person_id"] in (p2, None)


async def test_decisions_and_hidden_photos_are_untouched(engine, world):
    async with engine.begin() as conn:
        w = world
        asset = await make_asset(conn)
        ignored = await make_face(conn, asset, w["model"], near(w["base"], 0.9, new_seed()),
                                  status="ignored", user_id=w["user"])
        before = await face_row(conn, ignored)
        out = await suggest_for_asset(conn, asset)
        assert not out.changed and await face_row(conn, ignored) == before

        hidden = await make_asset(conn, hidden=True)
        f = await make_face(conn, hidden, w["model"], near(w["base"], 0.9, new_seed()))
        assert not (await suggest_for_asset(conn, hidden)).changed
        assert (await face_row(conn, f))["person_status"] == "none"


async def test_person_job(engine, world):
    async with engine.begin() as conn:
        w = world
        s = new_seed()
        good_a = await make_asset(conn)
        good = await make_face(conn, good_a, w["model"], near(w["base"], 0.9, s))
        weak = await make_face(conn, await make_asset(conn), w["model"], near(w["base"], 0.3, s + 1))
        rej_a = await make_asset(conn)
        rej = await make_face(conn, rej_a, w["model"], near(w["base"], 0.9, s + 2))
        await conn.execute(
            text("INSERT INTO face_rejections (face_id, person_id, decided_by) VALUES (:f, :p, :u)"),
            {"f": rej, "p": w["person"], "u": w["user"]},
        )
        hidden = await make_face(conn, await make_asset(conn, hidden=True), w["model"], near(w["base"], 0.9, s + 3))
        # a photo where the person is confirmed on another face: its suggestion is dropped
        both = await make_asset(conn)
        await make_face(conn, both, w["model"], near(w["base"], 0.99, s + 4), box=(0, 0, 0.2, 0.2),
                        person_id=w["person"], status="confirmed", user_id=w["user"])
        stale = await make_face(conn, both, w["model"], near(w["base"], 0.9, s + 5), box=(0.5, 0.5, 0.2, 0.2),
                                person_id=w["person"], status="suggested", score=0.9)
        # another person's better suggestion stays
        p2 = await make_person(conn, w["user"])
        held_a = await make_asset(conn)
        held = await make_face(conn, held_a, w["model"], near(w["base"], 0.6, s + 6),
                               person_id=p2, status="suggested", score=0.95)

        out = await suggest_for_person(conn, w["person"])
        assert (await face_row(conn, good))["person_id"] == w["person"]
        assert (await face_row(conn, weak))["person_status"] == "none"
        assert (await face_row(conn, rej))["person_status"] == "none"
        assert (await face_row(conn, hidden))["person_status"] == "none"
        assert (await face_row(conn, stale))["person_status"] == "none"
        assert (await face_row(conn, held))["person_id"] == p2
        assert w["person"] in out.persons and good_a in out.assets


async def test_person_job_uses_every_confirmed_face(engine, world):
    """An unnamed face close only to the oldest of many confirmed faces is still suggested."""
    async with engine.begin() as conn:
        w = world  # the fixture's confirmed face (vector `base`) is the oldest
        for _ in range(230):  # more than the 200 the job once read, all far from `base`
            await sample_faces(conn, w["user"], w["person"], rand_vec(new_seed()), w["model"])
        close = await make_face(conn, await make_asset(conn), w["model"], near(w["base"], 0.8, new_seed()))
        out = await suggest_for_person(conn, w["person"])
        r = await face_row(conn, close)
        assert (r["person_id"], r["person_status"]) == (w["person"], "suggested")
        assert r["match_score"] == pytest.approx(0.8, abs=0.01)
        assert w["person"] in out.persons


async def test_person_job_follows_a_merge(engine, world):
    async with engine.begin() as conn:
        w = world
        target = await make_person(conn, w["user"])
        await sample_faces(conn, w["user"], target, w["base"], w["model"])
        await conn.execute(text("UPDATE persons SET merged_into_id = :t WHERE id = :p"), {"t": target, "p": w["person"]})
        f = await make_face(conn, await make_asset(conn), w["model"], near(w["base"], 0.9, new_seed()))
        await suggest_for_person(conn, w["person"])
        assert (await face_row(conn, f))["person_id"] == target
        assert not (await suggest_for_person(conn, 2**40)).changed  # no such person


async def test_handler_runs_both_job_kinds(engine, settings, world):
    w = world
    async with engine.begin() as conn:
        asset = await make_asset(conn)
        by_asset = await make_face(conn, asset, w["model"], near(w["base"], 0.9, new_seed()))
        by_person = await make_face(conn, await make_asset(conn), w["model"], near(w["base"], 0.9, new_seed()))
        await enqueue(conn, "suggest_people", f"asset:{asset}", asset)
        await enqueue(conn, "suggest_people", f"person:{w['person']}", None, {"person_id": w["person"]})
    rows = await claim_jobs(engine, ["suggest_people"], 10)
    mine = [r for r in rows if r["dedupe_key"] in (f"asset:{asset}", f"person:{w['person']}")]
    assert len(mine) == 2
    for r in rows:
        ctx = JobContext(job_id=r["id"], job_type=r["job_type"], asset_id=r["asset_id"], payload=r["payload"] or {},
                         settings=settings, engine=engine, lease_token=r["lease_token"], attempt=r["attempts"])
        await suggest_people(ctx)
        assert ctx.finished
    async with engine.connect() as conn:
        assert (await face_row(conn, by_asset))["person_id"] == w["person"]
        assert (await face_row(conn, by_person))["person_id"] == w["person"]
        done = (await conn.execute(
            text("SELECT count(*) FROM jobs WHERE job_type = 'suggest_people' AND status = 'running'"))).scalar_one()
        assert done == 0


@pytest.mark.parametrize("query, index", [(_NEAREST_CONFIRMED, "faces_confirmed_hnsw"), (_NEAREST_UNDECIDED, "faces_undecided_hnsw")])
async def test_queries_can_use_their_index(engine, world, query, index):
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL enable_seqscan = off"))
        params = {"q": vector_literal(world["base"]), "m": world["model"], "n": 20}
        sql = query.text.replace(":q", "$Q").replace(":m", str(world["model"])).replace(":n", "20")
        plan = "\n".join((await conn.execute(
            text("EXPLAIN " + sql.replace("$Q", "'" + params["q"] + "'")))).scalars())
        assert index in plan
