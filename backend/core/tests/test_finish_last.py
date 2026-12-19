"""`JobContext.finish_last`: `finish_job` runs last, in the transaction of the handler's work.

Real concurrency on the test database: two connections, ordered by waiting for a lock to show up in
`pg_stat_activity`, not by sleeping.
"""

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.core.db import is_retryable, run_transaction, sqlstate
from backend.core.jobs import JobContext, LeaseLost, claim_jobs, enqueue, fail_job
from backend.core.security import hash_password_sync

TAG = "finish_last_test"


@pytest.fixture(autouse=True)
async def clean(engine):
    async def wipe():
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL session_replication_role = replica"))  # audit_log is append-only
            await conn.execute(text("DELETE FROM jobs"))
            await conn.execute(text("DELETE FROM audit_log WHERE action = :a"), {"a": TAG})
            await conn.execute(text("DELETE FROM persons WHERE name = :a"), {"a": TAG})
            await conn.execute(text("DELETE FROM users WHERE username = :a"), {"a": TAG})

    await wipe()
    yield
    await wipe()


async def running_job(settings, engine, key="k") -> JobContext:
    async with engine.begin() as conn:
        await enqueue(conn, "suggest_people", key, payload={"person_id": 1})
    row = (await claim_jobs(engine, ["suggest_people"], 1))[0]
    return JobContext(
        job_id=row["id"], job_type=row["job_type"], asset_id=None, payload={}, settings=settings,
        engine=engine, lease_token=row["lease_token"], attempt=row["attempts"],
    )


async def job_row(engine, job_id):
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT * FROM jobs WHERE id = :i"), {"i": job_id})).mappings().one()


async def stored(engine) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT count(*) FROM audit_log WHERE action = :a"), {"a": TAG})).scalar_one()


async def store(conn):
    await conn.execute(text("INSERT INTO audit_log (action, entity_type) VALUES (:a, 'x')"), {"a": TAG})


async def a_person(engine) -> int:
    async with engine.begin() as conn:
        uid = (await conn.execute(text(
            "INSERT INTO users (username, display_name, password_hash) VALUES (:n, :n, :p) RETURNING id"
        ), {"n": TAG, "p": hash_password_sync("x" * 12)})).scalar_one()
        return (await conn.execute(text(
            "INSERT INTO persons (name, created_by) VALUES (:n, :u) RETURNING id"), {"n": TAG, "u": uid})).scalar_one()


async def wait_for_lock_wait(engine, timeout=10):
    """Returns when some backend of the test database waits for a lock."""
    async with asyncio.timeout(timeout):
        while True:
            async with engine.connect() as conn:
                n = (await conn.execute(text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                    " AND wait_event_type = 'Lock'"))).scalar_one()
            if n:
                return
            await asyncio.sleep(0.02)


async def test_finish_last_stores_and_finishes(settings, engine):
    ctx = await running_job(settings, engine)
    async with ctx.finish_last() as conn:
        await store(conn)
        assert (await job_row(engine, ctx.job_id))["status"] == "running"  # not finished before the end
    assert ctx.finished and await stored(engine) == 1
    assert (await job_row(engine, ctx.job_id))["status"] == "done"


async def test_finish_last_stores_nothing_when_lease_is_lost(settings, engine):
    ctx = await running_job(settings, engine)
    with pytest.raises(LeaseLost):
        async with ctx.finish_last() as conn:
            await store(conn)
            # another runner takes the job over while the work is going on
            assert await fail_job(engine, ctx.job_id, ctx.lease_token, "x", "x", release=True) == "queued"
            new = (await claim_jobs(engine, ["suggest_people"], 1))[0]
            assert new["lease_token"] != ctx.lease_token
    assert not ctx.finished and await stored(engine) == 0
    row = await job_row(engine, ctx.job_id)
    assert (row["status"], row["lease_token"]) == ("running", new["lease_token"])  # the new owner is untouched


async def test_finish_last_stores_nothing_when_the_work_fails(settings, engine):
    ctx = await running_job(settings, engine)
    with pytest.raises(ValueError):
        async with ctx.finish_last() as conn:
            await store(conn)
            raise ValueError
    assert await stored(engine) == 0 and (await job_row(engine, ctx.job_id))["status"] == "running"


async def test_rerun_set_during_the_work_requeues(settings, engine):
    ctx = await running_job(settings, engine)
    async with ctx.finish_last() as conn:
        await store(conn)
        await ctx.heartbeat({"x": 1})  # not blocked: the job row is free while the work runs
        async with asyncio.timeout(5):  # a decision enqueues the same job: no wait either
            async with engine.begin() as other:
                await enqueue(other, "suggest_people", "k", payload={"person_id": 1})
        assert (await job_row(engine, ctx.job_id))["rerun"] is True
    row = await job_row(engine, ctx.job_id)
    assert (row["status"], row["rerun"], row["attempts"]) == ("queued", False, 0)
    assert await stored(engine) == 1


async def deadlock_scenario(settings, engine, use_last: bool):
    """The decision locks the person, then enqueues the job; the handler touches the same person."""
    person = await a_person(engine)
    ctx = await running_job(settings, engine)
    decision = await engine.connect()
    await decision.begin()
    await decision.execute(text("SELECT id FROM persons WHERE id = :i FOR UPDATE"), {"i": person})

    async def handler():
        finish = ctx.finish_last() if use_last else ctx.finish()
        async with finish as conn:  # finish(): job row first, then the person
            await conn.execute(text("UPDATE persons SET updated_at = now() WHERE id = :i"), {"i": person})

    async def decide():
        await wait_for_lock_wait(engine)  # the handler waits for the person
        await enqueue(decision, "suggest_people", "k", payload={"person_id": 1})
        await decision.commit()

    results = await asyncio.gather(handler(), decide(), return_exceptions=True)
    await decision.close()
    return ctx, results


async def test_old_finish_deadlocks_with_a_decision(settings, engine):
    ctx, results = await deadlock_scenario(settings, engine, use_last=False)
    states = [sqlstate(r) for r in results if isinstance(r, BaseException)]
    assert states == ["40P01"], results  # this is the bug finish_last avoids


async def test_finish_last_does_not_deadlock_with_a_decision(settings, engine):
    ctx, results = await deadlock_scenario(settings, engine, use_last=True)
    assert results == [None, None]
    row = await job_row(engine, ctx.job_id)
    assert (row["status"], row["rerun"]) == ("queued", False)  # the decision's request is not lost


async def test_run_transaction_retries_only_cancelled_transactions(engine):
    calls = []

    async def cancelled_once(conn):
        calls.append(1)
        await store(conn)
        if len(calls) == 1:
            await conn.execute(text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '40P01'; END $$"))
        return "ok"

    assert await run_transaction(engine, cancelled_once) == "ok"
    assert len(calls) == 2 and await stored(engine) == 1  # the first try left nothing behind

    async def always(conn):
        await conn.execute(text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '40001'; END $$"))

    with pytest.raises(Exception) as e:  # noqa: PT011
        await run_transaction(engine, always)
    assert is_retryable(e.value) and sqlstate(e.value) == "40001"

    n = []

    async def other_error(conn):
        n.append(1)
        await conn.execute(text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '23505'; END $$"))

    with pytest.raises(DBAPIError):
        await run_transaction(engine, other_error)
    assert n == [1]  # not retried
