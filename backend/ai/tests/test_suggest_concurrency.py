"""suggest_people / suggest_groups against decisions: real connections, deterministic order, no sleeps.

The order is made by pausing one side at a named point (after a statement ran) and waiting for the
other side to show up as a lock wait in `pg_stat_activity`. Synthetic vectors only.
"""

import asyncio
import logging
import time
import uuid

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.ai.handlers import HANDLERS
from backend.ai.store import store_clusters
from backend.ai.suggest import suggest_groups, suggest_people
from backend.ai.tests.helpers import (
    face_model,
    make_asset,
    make_face,
    make_person,
    near,
    new_seed,
    rand_vec,
    sample_faces,
)
from backend.api import people
from backend.api.app import create_app
from backend.core.jobs import JobContext, claim_jobs, enqueue
from backend.core.runner import JobRunner
from backend.core.security import hash_password_sync

JOB_TYPES = ("suggest_people", "suggest_groups")
PASSWORD = "correct horse battery"


@pytest_asyncio.fixture(scope="module")
async def app(settings, engine):
    application = create_app(settings, run_background=False)
    async with application.router.lifespan_context(application):
        yield application


@pytest_asyncio.fixture(scope="module")
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/v1") as c:
        yield c


async def make_member(engine, client):
    """A signed-in member. Returns (user id, auth headers)."""
    name = "c" + uuid.uuid4().hex[:10]
    async with engine.begin() as conn:
        uid = (await conn.execute(
            text("INSERT INTO users (username, display_name, password_hash) VALUES (:n, :n, :p) RETURNING id"),
            {"n": name, "p": hash_password_sync(PASSWORD)})).scalar_one()
    r = await client.post("/auth/login", json={"username": name, "password": PASSWORD, "client_name": "test"})
    assert r.status_code == 200, r.text
    return uid, {"Authorization": f"Bearer {r.json()['token']}"}


@pytest.fixture(autouse=True)
async def clean_jobs(engine):
    async def wipe():
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM jobs WHERE job_type = ANY(:t)"), {"t": list(JOB_TYPES)})

    await wipe()
    yield
    await wipe()


@pytest.fixture
async def world(engine, client):
    """A person with one confirmed face, a group of four undecided faces near it, and a loose
    undecided face near it (the job suggests it; no decision touches it)."""
    user, headers = await make_member(engine, client)
    async with engine.begin() as conn:
        model = await face_model(conn)
        person = await make_person(conn, user)
        base = rand_vec(new_seed())
        await sample_faces(conn, user, person, base, model)
        members = [await make_face(conn, await make_asset(conn), model, near(base, 0.9, new_seed())) for _ in range(4)]
        loose = await make_face(conn, await make_asset(conn), model, near(base, 0.9, new_seed()))
        assert await store_clusters(conn, model, [members]) == 1
        cluster = (await conn.execute(text("SELECT cluster_id FROM faces WHERE id = :f"), {"f": members[0]})).scalar_one()
    return {"model": model, "user": user, "headers": headers, "person": person, "base": base,
            "members": members, "loose": loose, "cluster": cluster}


# ------------------------------------------------------------------ helpers


async def wait_for_lock_wait(engine, timeout=10):
    async with asyncio.timeout(timeout):
        while True:
            async with engine.connect() as conn:
                n = (await conn.execute(text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                    " AND wait_event_type = 'Lock'"))).scalar_one()
            if n:
                return
            await asyncio.sleep(0.02)


class Pause:
    """Holds a statement's caller after it ran, until released. `match` picks the statement."""

    def __init__(self, monkeypatch, match):
        self.reached, self.release = asyncio.Event(), asyncio.Event()
        real = AsyncConnection.execute
        me = self

        async def execute(conn, statement, *a, **kw):
            result = await real(conn, statement, *a, **kw)
            if not me.reached.is_set() and match(str(statement)):
                me.reached.set()
                await me.release.wait()
            return result

        monkeypatch.setattr(AsyncConnection, "execute", execute)

    async def wait(self):
        async with asyncio.timeout(10):
            await self.reached.wait()


def pause_decision_after_follow_up(monkeypatch):
    """The decision has done all its work (locks held, jobs enqueued) and waits before the commit."""
    reached, release = asyncio.Event(), asyncio.Event()
    real = people._follow_up

    async def wrapper(conn, *a, **kw):
        await real(conn, *a, **kw)
        if not reached.is_set():
            reached.set()
            await release.wait()

    monkeypatch.setattr(people, "_follow_up", wrapper)
    return reached, release


async def claimed(engine, settings, job_type, key, payload=None) -> JobContext:
    async with engine.begin() as conn:
        await enqueue(conn, job_type, key, payload=payload or {})
        await conn.execute(text("UPDATE jobs SET run_after = now() WHERE job_type = :t AND status = 'queued'"),
                           {"t": job_type})  # storing the groups queued it for 20 s later
    (r,) = await claim_jobs(engine, [job_type], 1)
    return JobContext(job_id=r["id"], job_type=r["job_type"], asset_id=r["asset_id"], payload=r["payload"] or {},
                      settings=settings, engine=engine, lease_token=r["lease_token"], attempt=r["attempts"])


async def person_job(engine, settings, person):
    return await claimed(engine, settings, "suggest_people", f"person:{person}", {"person_id": person})


async def job_status(engine, job_type, key=None):
    async with engine.connect() as conn:
        rows = (await conn.execute(
            text("SELECT status, rerun, attempts FROM jobs WHERE job_type = :t ORDER BY id"), {"t": job_type})).all()
    return [tuple(r) for r in rows]


async def faces_of(engine, ids):
    async with engine.connect() as conn:
        rows = (await conn.execute(
            text("SELECT id, person_id, person_status, match_score, decided_by FROM faces WHERE id = ANY(:i) ORDER BY id"),
            {"i": ids})).mappings().all()
    return rows


def decide(client, w):
    return asyncio.create_task(client.post(
        f"/face-clusters/{w['cluster']}/decision", headers=w["headers"],
        json={"action": "confirm", "person_id": w["person"]}))


def assert_confirmed(rows, person):
    assert all((r["person_id"], r["person_status"], r["match_score"]) == (person, "confirmed", None) and r["decided_by"]
               for r in rows), rows


def locks_waiting_for(statement: str, *needles: str) -> bool:
    return all(n in statement for n in needles)


NO_RETRY = "cancelled (SQLSTATE"


# ------------------------------------------------------------------ suggest_people (person job)


async def test_person_job_first_then_decision(engine, settings, client, world, monkeypatch, caplog):
    w = world
    ctx = await person_job(engine, settings, w["person"])
    pause = Pause(monkeypatch, lambda s: "FOR UPDATE OF f" in s and "'suggested'" in s)  # job holds its locks
    with caplog.at_level(logging.WARNING):
        job = asyncio.create_task(suggest_people(ctx))
        await pause.wait()
        decision = decide(client, w)
        await wait_for_lock_wait(engine)  # the decision waits for the job's faces
        pause.release.set()
        await job
        r = await decision
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == 4
    assert ctx.finished
    assert_confirmed(await faces_of(engine, w["members"]), w["person"])
    (loose,) = await faces_of(engine, [w["loose"]])
    assert (loose["person_id"], loose["person_status"]) == (w["person"], "suggested")  # the job's work stayed
    assert ("queued", False, 0) in await job_status(engine, "suggest_people")  # the decision queued it again
    assert not any(NO_RETRY in m for m in caplog.messages)


async def test_decision_first_then_person_job(engine, settings, client, world, monkeypatch, caplog):
    w = world
    ctx = await person_job(engine, settings, w["person"])
    reached, release = pause_decision_after_follow_up(monkeypatch)
    with caplog.at_level(logging.WARNING):
        decision = decide(client, w)
        async with asyncio.timeout(10):
            await reached.wait()  # the decision holds the faces and has set `rerun` on the running job
        job = asyncio.create_task(suggest_people(ctx))
        await wait_for_lock_wait(engine)  # the job waits for the decision's faces
        release.set()
        r = await decision
        await job
    assert r.status_code == 200, r.text
    assert ctx.finished
    assert_confirmed(await faces_of(engine, w["members"]), w["person"])  # the job did not touch them
    assert await job_status(engine, "suggest_people") == [("queued", False, 0)]  # run again, as asked
    assert not any(NO_RETRY in m for m in caplog.messages)


async def test_decision_during_the_reading_wins(engine, settings, client, world, monkeypatch):
    """The decision is made after the vector queries and before the job takes its locks."""
    w = world
    ctx = await person_job(engine, settings, w["person"])
    pause = Pause(monkeypatch, lambda s: "decided_by IS NULL AND model_id" in s and "halfvec" in s)
    job = asyncio.create_task(suggest_people(ctx))
    await pause.wait()
    r = await decide(client, w)
    assert r.status_code == 200, r.text
    pause.release.set()
    await job
    assert_confirmed(await faces_of(engine, w["members"]), w["person"])  # a suggestion never overwrote it
    (loose,) = await faces_of(engine, [w["loose"]])
    assert (loose["person_id"], loose["person_status"]) == (w["person"], "suggested")
    assert await job_status(engine, "suggest_people") == [("queued", False, 0)]


async def test_person_job_without_anything_to_do_finishes(engine, settings, world):
    far = await person_job(engine, settings, world["person"])
    async with engine.begin() as conn:  # no confirmed face left: no source, no candidate
        await conn.execute(text("SET LOCAL session_replication_role = replica"))
        await conn.execute(text("UPDATE faces SET person_status = 'none', person_id = NULL, decided_by = NULL,"
                                " decided_at = NULL WHERE person_id = :p AND person_status = 'confirmed'"),
                           {"p": world["person"]})
    await suggest_people(far)
    assert far.finished
    assert await job_status(engine, "suggest_people") == [("done", False, 1)]


async def test_cancelled_transaction_is_run_again_at_once(engine, settings, world, monkeypatch, caplog):
    ctx = await person_job(engine, settings, world["person"])
    from backend.ai import suggest

    real = suggest.suggest_for_person
    calls = []

    async def cancelled_once(conn, person_id):
        out = await real(conn, person_id)
        calls.append(1)
        if len(calls) == 1:
            await conn.execute(text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '40P01'; END $$"))
        return out

    monkeypatch.setattr(suggest, "suggest_for_person", cancelled_once)
    with caplog.at_level(logging.WARNING):
        await suggest_people(ctx)
    assert len(calls) == 2 and ctx.finished
    assert await job_status(engine, "suggest_people") == [("done", False, 1)]
    (loose,) = await faces_of(engine, [world["loose"]])
    assert loose["person_status"] == "suggested"
    assert any(NO_RETRY in m for m in caplog.messages)


# ------------------------------------------------------------------ suggest_groups


def groups_done(s):
    return "suggest_face_clusters(CAST(:p AS real))" in s


async def test_groups_job_first_then_decision(engine, settings, client, world, monkeypatch, caplog):
    w = world
    ctx = await claimed(engine, settings, "suggest_groups", "library")
    pause = Pause(monkeypatch, groups_done)  # the job has written the group's new match: row locked
    with caplog.at_level(logging.WARNING):
        job = asyncio.create_task(suggest_groups(ctx))
        await pause.wait()
        decision = decide(client, w)
        await wait_for_lock_wait(engine)
        pause.release.set()
        await job
        r = await decision
    assert r.status_code == 200, r.text
    assert ctx.finished
    assert_confirmed(await faces_of(engine, w["members"]), w["person"])
    assert ("queued", False, 0) in await job_status(engine, "suggest_groups")
    assert not any(NO_RETRY in m for m in caplog.messages)


async def test_decision_first_then_groups_job(engine, settings, client, world, monkeypatch, caplog):
    w = world
    ctx = await claimed(engine, settings, "suggest_groups", "library")
    reached, release = pause_decision_after_follow_up(monkeypatch)
    with caplog.at_level(logging.WARNING):
        decision = decide(client, w)
        async with asyncio.timeout(10):
            await reached.wait()
        job = asyncio.create_task(suggest_groups(ctx))
        await wait_for_lock_wait(engine)  # the job's write waits for the group the decision holds
        release.set()
        r = await decision
        await job
    assert r.status_code == 200, r.text
    assert ctx.finished
    assert_confirmed(await faces_of(engine, w["members"]), w["person"])
    assert await job_status(engine, "suggest_groups") == [("queued", False, 0)]  # run again
    assert not any(NO_RETRY in m for m in caplog.messages)


# ------------------------------------------------------------------ stress and timing


async def many_groups(engine, w, n_groups, people_n):
    """`n_groups` groups of 4 faces, group i around the base of person i % people_n (one call: it
    replaces all groups). Returns [(person, [face ids])]."""
    async with engine.begin() as conn:
        model = w["model"]
        persons = []
        for _ in range(people_n):
            p = await make_person(conn, w["user"])
            base = rand_vec(new_seed())
            await sample_faces(conn, w["user"], p, base, model)
            persons.append((p, base))
        groups, wanted = [], []
        for i in range(n_groups):
            p, base = persons[i % people_n]
            faces = [await make_face(conn, await make_asset(conn), model, near(base, 0.85, new_seed())) for _ in range(4)]
            groups.append(faces)
            wanted.append((p, faces))
        for _p, base in persons:  # loose faces for the person jobs to suggest
            for _ in range(10):
                await make_face(conn, await make_asset(conn), model, near(base, 0.85, new_seed()))
        assert await store_clusters(conn, model, groups) == n_groups
    return wanted


async def test_forty_groups_confirmed_at_full_speed_while_the_runner_works(engine, settings, client, world):
    w = world
    wanted = await many_groups(engine, w, 40, 3)
    async with engine.connect() as conn:
        clusters = [
            (await conn.execute(text("SELECT cluster_id FROM faces WHERE id = :f"), {"f": faces[0]})).scalar_one()
            for _, faces in wanted
        ]
    runner = JobRunner(settings, engine, handlers=dict(HANDLERS))
    task = asyncio.create_task(runner.run())
    stop = asyncio.Event()

    async def hurry():  # suggest_groups waits 20 s by design; here it runs all the time
        while not stop.is_set():
            async with engine.begin() as conn:
                await conn.execute(text("UPDATE jobs SET run_after = now() WHERE status = 'queued'"
                                            " AND job_type = 'suggest_groups'"))  # one row: no lock cycle
            await asyncio.sleep(0.05)

    hurrying = asyncio.create_task(hurry())
    codes, slowest = [], 0.0
    try:
        for (person, _faces), cluster in zip(wanted, clusters, strict=True):
            t = time.perf_counter()
            r = await client.post(f"/face-clusters/{cluster}/decision", headers=w["headers"],
                                  json={"action": "confirm", "person_id": person})
            slowest = max(slowest, time.perf_counter() - t)
            codes.append((r.status_code, r.json().get("changed") if r.status_code == 200 else r.text))
        async with asyncio.timeout(60):
            while True:  # all jobs done, nothing queued again
                states = {s for s, *_ in await job_status(engine, "suggest_people")} | {
                    s for s, *_ in await job_status(engine, "suggest_groups")}
                if states <= {"done"}:
                    break
                await asyncio.sleep(0.1)
    finally:
        stop.set()
        await hurrying
        runner.stop()
        await task
    print(f"\nstress: 40 decisions, slowest answer {slowest * 1000:.0f} ms")  # noqa: T201
    assert codes == [(200, 4)] * 40, codes
    for person, faces in wanted:
        assert_confirmed(await faces_of(engine, faces), person)
    async with engine.connect() as conn:
        failed = (await conn.execute(text("SELECT count(*) FROM jobs WHERE status = 'failed'"))).scalar_one()
    assert failed == 0


async def test_group_run_over_many_groups_does_not_hold_decisions_up(engine, settings, client, world, capsys):
    """Measures: how long the job holds group rows, and how long a decision waits for it."""
    w = world
    wanted = await many_groups(engine, w, 150, 3)
    async with engine.connect() as conn:
        clusters = [
            (await conn.execute(text("SELECT cluster_id FROM faces WHERE id = :f"), {"f": faces[0]})).scalar_one()
            for _, faces in wanted[:30]
        ]
    # every group changes its match: clear them, so the run has 150 rows to write
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE face_clusters SET match_face_id = NULL, match_score = NULL"))
    ctx = await claimed(engine, settings, "suggest_groups", "library")
    marks: dict[str, float] = {}
    real = AsyncConnection.execute

    async def timed(conn, statement, *a, **kw):
        s = str(statement)
        result = await real(conn, statement, *a, **kw)
        if "suggest_face_clusters(CAST(:p AS real))" in s:
            marks["written"] = time.perf_counter()
        if "finish_job" in s:
            marks["finished"] = time.perf_counter()
        return result

    AsyncConnection.execute = timed  # restored below
    start = time.perf_counter()
    job = asyncio.create_task(suggest_groups(ctx))
    waits = []
    try:
        for (person, _f), cluster in zip(wanted[:30], clusters, strict=True):
            t = time.perf_counter()
            r = await client.post(f"/face-clusters/{cluster}/decision", headers=w["headers"],
                                  json={"action": "confirm", "person_id": person})
            assert r.status_code == 200, r.text
            waits.append(time.perf_counter() - t)
        await job
    finally:
        AsyncConnection.execute = real
    end = time.perf_counter()
    held = marks["finished"] - marks["written"]  # from the group write to finish_job (the commit follows)
    print(f"\ngroups run: total {end - start:.2f} s, function {marks["written"] - start:.2f} s, group rows held {held * 1000:.0f} ms, "  # noqa: T201
          f"slowest decision during the run {max(waits) * 1000:.0f} ms")
    assert ctx.finished
    assert max(waits) < 5
