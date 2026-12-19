"""A transaction the database cancels (deadlock 40P01) is run again, and its effects land once."""

import json
import logging

import asyncpg
import httpx
import pytest
from sqlalchemy import text

from backend.api import people
from backend.api.tests.aihelp import (
    FACE_MODEL,
    make_asset,
    make_cluster,
    make_face,
    make_model,
    make_person,
    unit,
    wipe,
)
from backend.core.db import asyncpg_dsn
from backend.core.events import CHANNEL

pytestmark = pytest.mark.usefixtures("clean")

RAISE = "DO $$ BEGIN RAISE EXCEPTION 'cancelled' USING ERRCODE = '40P01'; END $$"


@pytest.fixture
async def clean(engine):
    await wipe(engine)
    yield
    await wipe(engine)


@pytest.fixture
async def events(settings):
    got: list[dict] = []
    conn = await asyncpg.connect(asyncpg_dsn(settings.database_url))
    await conn.add_listener(CHANNEL, lambda _c, _p, _ch, payload: got.append(json.loads(payload)))
    yield got
    await conn.close()


def fail_after_follow_up(monkeypatch, times: int) -> list[int]:
    """`_follow_up` does all its work, then the database cancels the transaction `times` times."""
    calls: list[int] = []
    real = people._follow_up

    async def wrapper(conn, *a, **kw):
        await real(conn, *a, **kw)
        calls.append(1)
        if len(calls) <= times:
            await conn.execute(text(RAISE))

    monkeypatch.setattr(people, "_follow_up", wrapper)
    return calls


async def counts(engine, action):
    async with engine.connect() as conn:
        audit = (await conn.execute(text("SELECT count(*) FROM audit_log WHERE action = :a"), {"a": action})).scalar_one()
        jobs = (await conn.execute(text("SELECT job_type, dedupe_key FROM jobs ORDER BY 1, 2"))).all()
    return audit, [tuple(j) for j in jobs]


def kinds(events):
    return sorted(e["type"] for e in events)


async def settle():
    import asyncio

    await asyncio.sleep(0.3)  # NOTIFY reaches the listener after the commit


async def test_decide_faces_retried_and_applied_once(client, users, engine, monkeypatch, events):
    ann = users["ann"][1]
    fm = await make_model(engine, "face", FACE_MODEL)
    p = await make_person(engine, "A", users["ann"][0])
    a1 = await make_asset(engine, "d1.jpg")
    f1 = await make_face(engine, a1, fm, unit(512, (0, 1.0)))
    calls = fail_after_follow_up(monkeypatch, 1)
    r = await client.post("/faces/decisions", headers=ann, json={"decisions": [
        {"face_id": f1, "revision": 1, "action": "confirm", "person_id": p}]})
    assert r.status_code == 200, r.text
    assert [x["result"] for x in r.json()["results"]] == ["applied"]
    assert len(calls) == 2
    async with engine.connect() as conn:
        face = (await conn.execute(text("SELECT person_id, person_status, revision FROM faces WHERE id = :i"), {"i": f1})).one()
    assert tuple(face) == (p, "confirmed", 2)  # changed once, not twice
    audit, jobs = await counts(engine, "faces.decide")
    assert audit == 1
    assert jobs == [("suggest_groups", "library"), ("suggest_people", f"person:{p}")]
    await settle()
    assert kinds(events) == ["asset.changed", "person.changed"]  # the first try published nothing


async def test_decide_face_cluster_retried_and_applied_once(client, users, engine, monkeypatch, events):
    ann = users["ann"][1]
    fm = await make_model(engine, "face", FACE_MODEL)
    p = await make_person(engine, "A", users["ann"][0])
    cl = await make_cluster(engine, fm)
    faces = []
    for i in range(3):
        faces.append(await make_face(engine, await make_asset(engine, f"c{i}.jpg"), fm, unit(512, (i, 1.0)), cluster=cl))
    calls = fail_after_follow_up(monkeypatch, 2)  # the third try (the last) goes through
    r = await client.post(f"/face-clusters/{cl}/decision", headers=ann, json={"action": "confirm", "person_id": p})
    assert r.status_code == 200, r.text
    assert r.json() == {"matched": 3, "changed": 3, "skipped": 0, "change_id": None}
    assert len(calls) == 3
    async with engine.connect() as conn:
        revs = (await conn.execute(text("SELECT revision, person_status FROM faces WHERE cluster_id = :c"), {"c": cl})).all()
    assert [tuple(x) for x in revs] == [(2, "confirmed")] * 3
    audit, jobs = await counts(engine, "face_cluster.decide")
    assert audit == 1
    assert jobs == [("suggest_groups", "library"), ("suggest_people", f"person:{p}")]
    await settle()
    assert kinds(events) == ["asset.changed", "person.changed"]


async def test_merge_person_retried(client, users, engine, monkeypatch, events):
    root = users["root"][1]
    a = await make_person(engine, "A", users["ann"][0])
    b = await make_person(engine, "B", users["ann"][0])
    revs = {x["id"]: x["revision"] for x in (await client.get("/people", headers=root)).json()["items"]}
    real = people.queue_group_suggestions
    calls = []

    async def wrapper(conn, *args):
        await real(conn, *args)
        calls.append(1)
        if len(calls) == 1:
            await conn.execute(text(RAISE))

    monkeypatch.setattr(people, "queue_group_suggestions", wrapper)
    r = await client.post(f"/people/{a}/merge", headers=root, json={"revision": revs[a], "into_person_id": b, "into_revision": revs[b]})
    assert r.status_code == 200, r.text
    assert len(calls) == 2
    audit, jobs = await counts(engine, "person.merge")
    assert audit == 1 and jobs == [("suggest_groups", "library"), ("suggest_people", f"person:{b}")]
    await settle()
    assert kinds(events).count("resync") == 1 and kinds(events).count("person.changed") == 2


async def test_still_cancelled_after_three_tries_stores_nothing_and_logs_only_the_code(
    app, users, engine, monkeypatch, caplog
):
    ann = users["ann"][1]
    fm = await make_model(engine, "face", FACE_MODEL)
    p = await make_person(engine, "A", users["ann"][0])
    f1 = await make_face(engine, await make_asset(engine, "e1.jpg"), fm, unit(512, (0, 1.0)))
    calls = fail_after_follow_up(monkeypatch, 99)
    # like a real server: the 500/503 handler answers, the transport does not re-raise
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as client:
        with caplog.at_level(logging.WARNING):
            r = await client.post("/faces/decisions", headers=ann, json={"decisions": [
                {"face_id": f1, "revision": 1, "action": "confirm", "person_id": p}]})
    assert r.status_code == 503 and r.json()["code"] == "unavailable"
    assert len(calls) == 3
    async with engine.connect() as conn:
        face = (await conn.execute(text("SELECT person_status, revision FROM faces WHERE id = :i"), {"i": f1})).one()
    assert tuple(face) == ("none", 1)
    assert await counts(engine, "faces.decide") == (0, [])
    assert any("SQLSTATE 40P01" in m for m in caplog.messages)
    assert not any("database unavailable" in m for m in caplog.messages)
