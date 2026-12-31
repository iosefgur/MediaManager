import asyncio

import pytest
from sqlalchemy import text

from backend.core.jobs import JobContext, JobError, LeaseLost, enqueue
from backend.core.runner import JobRunner


@pytest.fixture(autouse=True)
async def clean(engine):
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs"))


async def put(engine, job_type, key="k", payload=None):
    async with engine.begin() as conn:
        return await enqueue(conn, job_type, key, payload=payload)


async def row(engine, job_id):
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT * FROM jobs WHERE id = :i"), {"i": job_id})).mappings().one()


async def until(check, timeout=10):
    async with asyncio.timeout(timeout):
        while not await check():
            await asyncio.sleep(0.05)


async def run_with(settings, engine, handlers, **kw):
    runner = JobRunner(settings, engine, handlers, **kw)
    task = asyncio.create_task(runner.run())
    return runner, task


async def stop(runner, task):
    runner.stop()
    await asyncio.wait_for(task, 10)


async def test_success_and_result_in_same_transaction(settings, engine):
    async def handler(ctx: JobContext):
        async with ctx.finish() as conn:
            await conn.execute(text("SELECT 1"))

    job = await put(engine, "make_previews")
    runner, task = await run_with(settings, engine, {"make_previews": handler})
    await until(lambda: _status(engine, job, "done"))
    await stop(runner, task)


async def _status(engine, job, want):
    return (await row(engine, job))["status"] == want


async def test_job_error_without_retry_fails_with_code(settings, engine):
    async def handler(ctx):
        raise JobError("corrupt_image", "asset 1", retry=False)

    job = await put(engine, "make_previews")
    runner, task = await run_with(settings, engine, {"make_previews": handler})
    await until(lambda: _status(engine, job, "failed"))
    r = await row(engine, job)
    assert (r["error_code"], r["attempts"]) == ("corrupt_image", 1)
    await stop(runner, task)


async def test_crash_is_retried_then_stops_without_leaking_message(settings, engine):
    async def handler(ctx):
        raise FileNotFoundError("C:/secret/name.jpg")

    job = await put(engine, "make_previews")
    async with engine.begin() as conn:  # no waiting between attempts
        await conn.execute(text("UPDATE jobs SET max_attempts = 2"))
    runner, task = await run_with(settings, engine, {"make_previews": handler})
    try:
        await until(lambda: _attempted(engine, job))
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE jobs SET run_after = now()"))
        runner.on_notify("nas")
        await until(lambda: _status(engine, job, "failed"))
    finally:
        await stop(runner, task)
    r =await row(engine, job)
    assert r["error_code"] == "internal_error"
    assert "secret" not in r["error_message"]


async def _attempted(engine, job):
    r = await row(engine, job)
    return r["status"] == "queued" and r["attempts"] == 1


async def test_handler_that_forgets_finish_fails(settings, engine):
    async def handler(ctx):
        return None

    job = await put(engine, "make_previews")
    runner, task = await run_with(settings, engine, {"make_previews": handler})
    await until(lambda: _status(engine, job, "failed"))
    assert (await row(engine, job))["error_code"] == "handler_error"
    await stop(runner, task)


async def test_automatic_heartbeat_extends_lease(settings, engine):
    release = asyncio.Event()

    async def handler(ctx):
        await release.wait()
        async with ctx.finish():
            pass

    job = await put(engine, "make_previews")
    runner, task = await run_with(settings, engine, {"make_previews": handler}, heartbeat_interval=0.2)
    await until(lambda: _status(engine, job, "running"))
    first = (await row(engine, job))["lease_expires_at"]
    await asyncio.sleep(0.8)
    assert (await row(engine, job))["lease_expires_at"] > first
    release.set()
    await until(lambda: _status(engine, job, "done"))
    await stop(runner, task)


async def test_lease_lost_cancels_handler_and_stores_nothing(settings, engine):
    seen = []

    async def handler(ctx):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            seen.append("cancelled")
            raise

    job = await put(engine, "make_previews")
    runner, task = await run_with(settings, engine, {"make_previews": handler}, heartbeat_interval=0.2)
    await until(lambda: _status(engine, job, "running"))
    async with engine.begin() as conn:  # somebody else took the job
        await conn.execute(text("UPDATE jobs SET lease_token = gen_random_uuid() WHERE id = :i"), {"i": job})
    await until(lambda: _ready(seen))
    assert (await row(engine, job))["status"] == "running"  # the runner did not touch it
    await stop(runner, task)


async def _ready(seen):
    return bool(seen)


async def test_finish_raises_lease_lost(settings, engine):
    async def handler(ctx):
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE jobs SET lease_token = gen_random_uuid() WHERE id = :i"), {"i": ctx.job_id})
        with pytest.raises(LeaseLost):
            async with ctx.finish():
                pytest.fail("must not get here")
        raise LeaseLost

    job = await put(engine, "make_previews")
    runner, task = await run_with(settings, engine, {"make_previews": handler})
    await until(lambda: _gone_from_runner(runner))
    assert (await row(engine, job))["status"] == "running"
    await stop(runner, task)


async def _gone_from_runner(runner):
    await asyncio.sleep(0.5)
    return not runner._running


async def test_write_types_wait_while_library_is_read_only(settings, engine):
    async def handler(ctx):
        async with ctx.finish():
            pass

    job = await put(engine, "write_xmp")
    runner, task = await run_with(settings, engine, {"write_xmp": handler})
    assert runner.claimable_types() == []
    await asyncio.sleep(0.6)
    assert (await row(engine, job))["status"] == "queued"
    runner.settings = settings.model_copy(update={"library_writable": True})
    runner.on_notify("nas")
    await until(lambda: _status(engine, job, "done"))
    await stop(runner, task)


async def test_unknown_type_is_not_claimed(settings, engine):
    job = await put(engine, "suggest_places")
    runner, task = await run_with(settings, engine, {})
    await asyncio.sleep(0.5)
    assert (await row(engine, job))["status"] == "queued"
    await stop(runner, task)


async def test_clean_shutdown_releases_job_without_using_an_attempt(settings, engine):
    async def handler(ctx):
        await asyncio.sleep(60)

    job = await put(engine, "make_previews")
    runner, task = await run_with(settings, engine, {"make_previews": handler})
    await until(lambda: _status(engine, job, "running"))
    await stop(runner, task)  # grace is 1 second
    r = await row(engine, job)
    assert (r["status"], r["attempts"]) == ("queued", 0)


@pytest.mark.parametrize("lane", [False, True])
async def test_extra_claimed_jobs_are_given_back_without_using_an_attempt(settings, engine, monkeypatch, lane):
    import backend.core.runner as runner_mod
    from backend.core.jobs import claim_jobs as real_claim

    job_type = "make_previews"
    if lane:  # any job type will do as the lane's
        monkeypatch.setattr(runner_mod, "LANE_JOB_TYPES", (job_type,))
    started = []

    async def handler(ctx):
        started.append(ctx.job_id)
        await asyncio.sleep(60)

    ids = [await put(engine, job_type, key=f"k{i}") for i in range(3)]

    async def greedy(eng, types, limit):  # the SQL bug: leases 3 whatever the limit
        return await real_claim(eng, types, 3)

    monkeypatch.setattr(runner_mod, "claim_jobs", greedy)
    runner = JobRunner(settings.model_copy(update={"job_concurrency": 1}), engine, {job_type: handler})
    assert await (runner._claim_lane({}) if lane else runner._claim_more({}))
    await until(lambda: _started(started))
    assert len(started) == 1
    rows = [await row(engine, i) for i in ids]
    by = {r["id"]: r for r in rows}
    assert (by[started[0]]["status"], by[started[0]]["attempts"]) == ("running", 1)
    others = [r for r in rows if r["id"] != started[0]]
    assert [(r["status"], r["attempts"], r["lease_token"]) for r in others] == [("queued", 0, None)] * 2
    runner.stop()
    await runner._drain()


async def _started(started):
    return bool(started)


async def test_notify_wakes_runner_faster_than_polling(settings, engine):
    from backend.core.db import listen

    async def handler(ctx):
        async with ctx.finish():
            pass

    slow = settings.model_copy(update={"job_poll_seconds": 30})
    runner, task = await run_with(slow, engine, {"make_previews": handler})
    stop_listen = asyncio.Event()
    ready = asyncio.Event()
    listener = asyncio.create_task(
        listen(settings.database_url, {"mm_jobs": runner.on_notify}, stop_listen, ready)
    )
    await asyncio.wait_for(ready.wait(), timeout=10)
    await asyncio.sleep(0.2)  # let the runner settle into its wait
    job = await put(engine, "make_previews")
    await until(lambda: _status(engine, job, "done"), timeout=5)
    stop_listen.set()
    await listener
    await stop(runner, task)
