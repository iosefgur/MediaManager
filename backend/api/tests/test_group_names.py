"""Suggested names for groups of unnamed faces (docs/openapi.yaml listFaceClusters, decideFaceCluster,
listFaces `undecided`; docs/architecture.md "Suggested name of a group"). Synthetic data only."""

import pytest
from sqlalchemy import text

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

pytestmark = pytest.mark.usefixtures("clean")


@pytest.fixture
async def clean(engine):
    await wipe(engine)
    yield
    await wipe(engine)


class G:
    """Helpers for one test: a face model, people and groups."""

    def __init__(self, engine, users):
        self.engine, self.users = engine, users
        self.fm = None
        self.n = 0

    async def model(self):
        if self.fm is None:
            self.fm = await make_model(self.engine, "face", FACE_MODEL)
        return self.fm

    async def person(self, name):
        return await make_person(self.engine, name, self.users["ann"][0])

    async def asset(self):
        self.n += 1
        return await make_asset(self.engine, f"gn{self.n}.jpg")

    async def confirmed(self, person, vec, asset=None):
        """A confirmed face of the person (a known face the groups are compared with)."""
        fm = await self.model()
        return await make_face(self.engine, asset or await self.asset(), fm, vec, person=person,
                               status="confirmed", user_id=self.users["ann"][0])

    async def group(self, vectors, *, statuses=None, assets=None):
        """A group with one undecided face per vector; returns (cluster id, [face ids])."""
        fm = await self.model()
        cluster = await make_cluster(self.engine, fm)
        faces = []
        for n, vec in enumerate(vectors):
            asset = assets[n] if assets else await self.asset()
            status = (statuses or {}).get(n, "none")
            person, match = (statuses or {}).get(("p", n)), 0.9 if status == "suggested" else None
            faces.append(await make_face(self.engine, asset, fm, vec, cluster=cluster, status=status,
                                         person=person, match=match))
        return cluster, faces

    async def match(self, cluster, face, score):
        async with self.engine.begin() as conn:
            await conn.execute(text("UPDATE face_clusters SET match_face_id = :f, match_score = :s WHERE id = :c"),
                               {"f": face, "s": score, "c": cluster})


@pytest.fixture
def g(engine, users):
    return G(engine, users)


def H(users, name="ann"):
    return users[name][1]


async def groups(client, users, **params):
    r = await client.get("/face-clusters", headers=H(users), params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def jobs(engine, job_type):
    async with engine.connect() as conn:
        rows = await conn.execute(
            text("SELECT dedupe_key, payload, run_after > now() AS later FROM jobs WHERE job_type = :t"),
            {"t": job_type})
        return [(r.dedupe_key, r.payload, r.later) for r in rows]


# ---- the list: suggestion, order, cursor ----


async def test_suggestion_order_and_names(client, users, engine, g):
    anna, ben = await g.person("Anna"), await g.person("Ben")
    fa = await g.confirmed(anna, unit(512, (0, 1.0)))
    fb = await g.confirmed(ben, unit(512, (1, 1.0)))
    big, _ = await g.group([unit(512, (5, 1.0))] * 5)        # no suggestion, largest
    low, _ = await g.group([unit(512, (2, 1.0))] * 2)        # suggests Ben, 0.61
    high, _ = await g.group([unit(512, (3, 1.0))] * 3)       # suggests Anna, 0.93
    mid, _ = await g.group([unit(512, (4, 1.0))] * 4)        # no suggestion
    await g.match(low, fb, 0.61)
    await g.match(high, fa, 0.93)
    r = await groups(client, users)
    assert [x["id"] for x in r["items"]] == [high, low, big, mid]  # by score, then by size
    sug = {x["id"]: x["suggestion"] for x in r["items"]}
    assert sug[high] == {"person_id": anna, "person_name": "Anna", "score": pytest.approx(0.93)}
    assert sug[low]["person_name"] == "Ben" and sug[big] is None and sug[mid] is None
    # a rename and a merge are seen at once, without a refresh
    survivor = await g.person("Anna Levi")
    async with engine.begin() as conn:
        await conn.execute(text("SELECT merge_persons(:s, :t)"), {"s": anna, "t": survivor})
    r = await groups(client, users)
    got = {x["id"]: x["suggestion"] for x in r["items"]}[high]
    assert (got["person_id"], got["person_name"]) == (survivor, "Anna Levi")  # never a merged person
    # a match face that is no longer confirmed suggests nobody, and the group moves down
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE faces SET person_id = NULL, person_status = 'none', decided_by = NULL,"
                                " decided_at = NULL WHERE id = :f"), {"f": fb})
    r = await groups(client, users)
    assert [x["id"] for x in r["items"]] == [high, big, mid, low]
    assert r["items"][-1]["suggestion"] is None


async def test_cursor_walks_both_parts_and_stale_cursors_do_not_fail(client, users, engine, g):
    anna = await g.person("Anna")
    fa = await g.confirmed(anna, unit(512, (0, 1.0)))
    made = []
    for k in range(3):
        c, _ = await g.group([unit(512, (10 + k, 1.0))] * 2)
        await g.match(c, fa, 0.9 - 0.1 * k)
        made.append(c)
    plain = [(await g.group([unit(512, (20 + k, 1.0))] * (2 + k)))[0] for k in range(3)]
    expect = [*made, *plain[::-1]]  # three suggested by score, then plain by size (largest first)
    seen, cursor = [], None
    while True:
        r = await groups(client, users, limit=2, **({"cursor": cursor} if cursor else {}))
        seen += [x["id"] for x in r["items"]]
        cursor = r["next_cursor"]
        if not cursor:
            break
    assert seen == expect
    # between two pages the first page's last group loses its suggestion: still 200, nothing breaks
    first = await groups(client, users, limit=2)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE face_clusters SET match_face_id = NULL, match_score = NULL WHERE id = :c"),
                           {"c": made[1]})
    r = await groups(client, users, limit=2, cursor=first["next_cursor"])
    assert r["items"]
    # a cursor of another kind, or a damaged key, is 422 invalid_cursor
    for bad in ("e30", first["next_cursor"][:-3] + "AAA"):
        resp = await client.get("/face-clusters", headers=H(users), params={"cursor": bad})
        assert resp.status_code == 422
    other = (await client.get("/people", headers=H(users))).status_code
    assert other == 200


async def test_faces_with_their_own_suggestion_stay_in_the_group(client, users, engine, g):
    anna = await g.person("Anna")
    shared = [await g.asset() for _ in range(3)]
    cluster, faces = await g.group([unit(512, (0, 1.0))] * 3, assets=shared,
                                   statuses={1: "suggested", ("p", 1): anna})
    [item] = (await groups(client, users))["items"]
    assert (item["id"], item["face_count"], item["photo_count"]) == (cluster, 3, 3)
    assert set(item["sample_face_ids"]) == set(faces)
    h = H(users)
    r = await client.get("/faces", headers=h, params={"cluster_id": cluster, "undecided": "true"})
    assert {f["id"] for f in r.json()["items"]} == set(faces)
    r = await client.get("/faces", headers=h, params={"cluster_id": cluster, "status": "none"})
    assert {f["id"] for f in r.json()["items"]} == {faces[0], faces[2]}  # `none` alone leaves one out
    r = await client.get("/faces", headers=h, params={"undecided": "true"})
    assert r.status_code == 200 and {f["id"] for f in r.json()["items"]} == set(faces)
    # a decided face is not undecided, and a group decision includes the suggested face
    await g.confirmed(anna, unit(512, (9, 1.0)))
    r = await client.get("/faces", headers=h, params={"cluster_id": cluster, "undecided": "true", "limit": 2})
    assert len(r.json()["items"]) == 2 and r.json()["next_cursor"]
    r = await client.post(f"/face-clusters/{cluster}/decision", headers=h, json={"action": "confirm", "person_id": anna})
    assert r.json() == {"matched": 3, "changed": 3, "skipped": 0, "change_id": None}


# ---- "no" ----


async def test_reject_refuses_the_faces_clears_their_suggestions_and_picks_the_next(client, users, engine, g):
    anna, ben = await g.person("Anna"), await g.person("Ben")
    fa = await g.confirmed(anna, unit(512, (0, 1.0)))
    await g.confirmed(ben, unit(512, (0, 1.0), (1, 0.5)))
    shared = [await g.asset() for _ in range(3)]
    cluster, faces = await g.group([unit(512, (0, 1.0))] * 3, assets=shared,
                                   statuses={0: "suggested", ("p", 0): anna})
    await g.match(cluster, fa, 0.99)
    h = H(users)
    r = await client.post(f"/face-clusters/{cluster}/decision", headers=h,
                          json={"action": "reject", "person_id": anna, "exclude_face_ids": [faces[2]]})
    assert r.status_code == 200 and r.json() == {"matched": 3, "changed": 2, "skipped": 1, "change_id": None}
    async with engine.connect() as conn:
        refused = {r_.face_id for r_ in await conn.execute(
            text("SELECT face_id FROM face_rejections WHERE person_id = :p"), {"p": anna})}
        state = {r_.id: (r_.person_status, r_.person_id, r_.decided_by) for r_ in await conn.execute(
            text("SELECT id, person_status, person_id, decided_by FROM faces WHERE id = ANY(:i)"), {"i": faces})}
    assert refused == {faces[0], faces[1]}
    assert state[faces[0]] == ("none", None, None)  # its own suggestion of Anna is gone, still undecided
    assert all(s[2] is None for s in state.values())
    # the next best suggestion came before the answer: two of three faces refuse Anna (a quarter or more)
    [item] = (await groups(client, users))["items"]
    assert item["suggestion"]["person_name"] == "Ben"
    assert await jobs(engine, "suggest_people") == [(f"asset:{shared[0]}", {}, False)]
    # again: nothing new
    r = await client.post(f"/face-clusters/{cluster}/decision", headers=h,
                          json={"action": "reject", "person_id": anna, "exclude_face_ids": [faces[2]]})
    assert r.json() == {"matched": 3, "changed": 0, "skipped": 3, "change_id": None}
    # confirm for Anna skips the refused faces; include_rejected names them after all
    r = await client.post(f"/face-clusters/{cluster}/decision", headers=h, json={"action": "confirm", "person_id": anna})
    assert r.json() == {"matched": 3, "changed": 1, "skipped": 2, "change_id": None}
    r = await client.post(f"/face-clusters/{cluster}/decision", headers=h,
                          json={"action": "confirm", "person_id": anna, "include_rejected": True})
    assert r.json() == {"matched": 2, "changed": 2, "skipped": 0, "change_id": None}


async def test_reject_with_no_next_suggestion_and_validation(client, users, engine, g):
    anna = await g.person("Anna")
    fa = await g.confirmed(anna, unit(512, (0, 1.0)))
    cluster, faces = await g.group([unit(512, (0, 1.0))] * 2)
    await g.match(cluster, fa, 0.9)
    h = H(users)
    for body in ({"action": "reject"}, {"action": "ignore", "include_rejected": True},
                 {"action": "reject", "person_id": anna, "include_rejected": True}):
        assert (await client.post(f"/face-clusters/{cluster}/decision", headers=h, json=body)).status_code == 422
    assert (await client.post("/face-clusters/999999/decision", headers=h,
                              json={"action": "reject", "person_id": anna})).status_code == 404
    assert (await client.post(f"/face-clusters/{cluster}/decision", headers=h,
                              json={"action": "reject", "person_id": 999999})).status_code == 404
    r = await client.post(f"/face-clusters/{cluster}/decision", headers=h, json={"action": "reject", "person_id": anna})
    assert r.json()["changed"] == 2
    [item] = (await groups(client, users))["items"]
    assert item["suggestion"] is None  # nobody else to offer
    # a group of up to four is barred by one refusal: a single wrong "no" in a larger group is not
    big, bf = await g.group([unit(512, (0, 1.0))] * 8)
    big_match = await g.confirmed(anna, unit(512, (0, 1.0)))
    await g.match(big, big_match, 0.9)
    r = await client.post(f"/face-clusters/{big}/decision", headers=h,
                          json={"action": "reject", "person_id": anna, "exclude_face_ids": bf[1:]})
    assert r.json()["changed"] == 1
    got = {x["id"]: x["suggestion"] for x in (await groups(client, users))["items"]}
    assert got[big]["person_name"] == "Anna"  # 1 of 8 does not bar her


async def test_reject_then_regroup_keeps_the_answer(client, users, engine, g):
    anna = await g.person("Anna")
    await g.confirmed(anna, unit(512, (0, 1.0)))
    old, faces = await g.group([unit(512, (0, 1.0))] * 2)
    h = H(users)
    await client.post(f"/face-clusters/{old}/decision", headers=h, json={"action": "reject", "person_id": anna})
    # regrouping: every group is replaced, the refusal stays with the faces
    fm = await g.model()
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM face_clusters"))
    new = await make_cluster(engine, fm)
    extra = await make_face(engine, await g.asset(), fm, unit(512, (0, 1.0)), cluster=new)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE faces SET cluster_id = :c WHERE id = ANY(:i)"), {"c": new, "i": faces})
    assert (await client.post(f"/face-clusters/{old}/decision", headers=h,
                              json={"action": "ignore"})).status_code == 404
    r = await client.post(f"/face-clusters/{new}/decision", headers=h, json={"action": "confirm", "person_id": anna})
    assert r.json() == {"matched": 3, "changed": 1, "skipped": 2, "change_id": None}
    async with engine.connect() as conn:
        named = (await conn.execute(text("SELECT id FROM faces WHERE person_id = :p AND decided_by IS NOT NULL"
                                         " AND cluster_id = :c"), {"p": anna, "c": new})).scalars().all()
    assert named == [extra]


# ---- "yes": one face per photo ----


async def test_confirm_names_one_face_of_a_photo_and_skips_photos_where_the_person_is(client, users, engine, g):
    anna = await g.person("Anna")
    shared, other, taken_by_anna = await g.asset(), await g.asset(), await g.asset()
    await g.confirmed(anna, unit(512, (7, 1.0)), asset=taken_by_anna)  # Anna is on this photo already
    near = unit(512, (0, 1.0))
    far = unit(512, (0, 1.0), (1, 1.0))
    cluster, faces = await g.group([far, near, near, near, near],
                                   assets=[shared, shared, other, taken_by_anna, await g.asset()])
    r = await client.post(f"/face-clusters/{cluster}/decision", headers=H(users),
                          json={"action": "confirm", "person_id": anna})
    # photo `shared` has two faces: the one nearest to the group's mean is named; `taken_by_anna` is skipped
    assert r.json() == {"matched": 5, "changed": 3, "skipped": 2, "change_id": None}
    async with engine.connect() as conn:
        named = set((await conn.execute(text("SELECT id FROM faces WHERE person_id = :p AND decided_by IS NOT NULL"
                                             " AND cluster_id = :c"), {"p": anna, "c": cluster})).scalars())
    assert named == {faces[1], faces[2], faces[4]}
    # a tie goes to the lower ID
    same = await g.asset()
    tie, tfaces = await g.group([near, near], assets=[same, same])
    r = await client.post(f"/face-clusters/{tie}/decision", headers=H(users), json={"action": "confirm", "person_id": anna})
    assert r.json()["changed"] == 1
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT id FROM faces WHERE cluster_id = :c AND decided_by IS NOT NULL"),
                                   {"c": tie})).scalars().all() == [tfaces[0]]


async def test_decide_faces_still_allows_a_second_face_on_a_photo(client, users, engine, g):
    anna = await g.person("Anna")
    shared = await g.asset()
    _, faces = await g.group([unit(512, (0, 1.0))] * 2, assets=[shared, shared])
    h = H(users)
    async with engine.connect() as conn:
        revs = {r.id: r.revision for r in await conn.execute(text("SELECT id, revision FROM faces"))}
    r = await client.post("/faces/decisions", headers=h, json={"decisions": [
        {"face_id": f, "revision": revs[f], "action": "confirm", "person_id": anna} for f in faces]})
    assert [x["result"] for x in r.json()["results"]] == ["applied", "applied"]


# ---- the refresh is queued, once, in the background ----


async def test_decisions_queue_one_delayed_suggest_groups_job(client, users, engine, g):
    anna, ben = await g.person("Anna"), await g.person("Ben")
    cluster, faces = await g.group([unit(512, (0, 1.0))] * 2)
    other, _ = await g.group([unit(512, (3, 1.0))] * 2)
    h = H(users)
    assert await jobs(engine, "suggest_groups") == []
    async with engine.connect() as conn:
        rev = (await conn.execute(text("SELECT revision FROM faces WHERE id = :i"), {"i": faces[0]})).scalar_one()
    r = await client.post("/faces/decisions", headers=h, json={"decisions": [
        {"face_id": faces[0], "revision": rev, "action": "confirm", "person_id": anna}]})
    assert r.status_code == 200
    [(key, payload, later)] = await jobs(engine, "suggest_groups")
    assert key == "library" and later is True  # it starts a few seconds later, so decisions share a run
    await client.post(f"/face-clusters/{other}/decision", headers=h, json={"action": "confirm", "person_id": ben})
    assert len(await jobs(engine, "suggest_groups")) == 1  # the same job
    # a decision that changes nothing queues nothing new; ignore queues nothing either
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'suggest_groups'"))
    await client.post(f"/face-clusters/{cluster}/decision", headers=h, json={"action": "ignore"})
    assert await jobs(engine, "suggest_groups") == []


async def test_merge_queues_suggest_groups_and_the_job_type_is_known(client, users, engine, g):
    a, b = await g.person("Anna"), await g.person("Anna B")
    revs = {p["id"]: p["revision"] for p in (await client.get("/people", headers=H(users))).json()["items"]}
    r = await client.post(f"/people/{a}/merge", headers=H(users, "root"),
                          json={"revision": revs[a], "into_person_id": b, "into_revision": revs[b]})
    assert r.status_code == 200, r.text
    assert [k for k, _, _ in await jobs(engine, "suggest_groups")] == ["library"]
    r = await client.get("/jobs", headers=H(users, "root"), params={"job_type": "suggest_groups"})
    assert r.status_code == 200 and [j["job_type"] for j in r.json()["items"]] == ["suggest_groups"]


async def test_a_decision_is_not_slowed_by_the_refresh(client, users, engine, g):
    """The refresh for all groups never runs inside a request: only its job is queued."""
    import time

    anna = await g.person("Anna")
    for k in range(40):
        await g.group([unit(512, (k, 1.0))] * 2)
    [cluster] = [(await groups(client, users))["items"][0]["id"]]
    t = time.perf_counter()
    r = await client.post(f"/face-clusters/{cluster}/decision", headers=H(users), json={"action": "confirm", "person_id": anna})
    assert r.status_code == 200 and time.perf_counter() - t < 1.0


async def test_suggested_total_first_page_only(client, users, engine, g):
    anna = await g.person("Anna")
    fa = await g.confirmed(anna, unit(512, (0, 1.0)))
    made = []
    for k in range(3):
        c, _ = await g.group([unit(512, (30 + k, 1.0))] * 2)
        await g.match(c, fa, 0.9 - 0.1 * k)
        made.append(c)
    for k in range(2):
        await g.group([unit(512, (40 + k, 1.0))] * 2)
    first = await groups(client, users, limit=1)
    assert first["suggested_total"] == 3 and len(first["items"]) == 1
    second = await groups(client, users, limit=1, cursor=first["next_cursor"])
    assert "suggested_total" not in second
    # a match face that is no longer confirmed is not counted
    stale, _ = await g.group([unit(512, (50, 1.0))] * 2)
    other = await g.confirmed(await g.person("Ben"), unit(512, (1, 1.0)))
    await g.match(stale, other, 0.5)
    assert (await groups(client, users, limit=2))["suggested_total"] == 4
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE faces SET person_id = NULL, person_status = 'none', decided_by = NULL,"
                                " decided_at = NULL WHERE id = :f"), {"f": other})
    assert (await groups(client, users, limit=2))["suggested_total"] == 3
