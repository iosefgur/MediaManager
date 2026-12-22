"""Scans: who may start one, the report, `found_by_scans` and the photo counts of `listScans`.

Scenario style (agents.md, section 8): a fixed, invented library and the exact photos every request
must find. Synthetic data only.

Scans (S1 < S2 < S3 < S4):
  S1 completed  added a1 a2 both ho(hidden original only) gone(all files missing)
  S2 completed  added n1 (make_previews queued), changed c1 (took the place of a2) and `both` (a row of
                its own, added by S1: the trigger of scan_assets is off for it, to prove "added wins")
  S3 failed     added f1
  S4 pre-0015   a completed scan that recorded nothing
"""

from datetime import datetime

import pytest
from sqlalchemy import text

from backend.api.tests.test_assets import asset, folder
from backend.core.jobs import enqueue

KEYS = ("a1", "a2", "both", "ho", "gone", "n1", "c1", "f1")


@pytest.fixture(scope="module")
async def world(engine, users):
    ids = {}
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))
        await conn.execute(text("DELETE FROM scan_runs"))
        root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
        top = await folder(conn, root, "ScanRep")
        orig = await folder(conn, top, "[Originals]")
        ids.update(top=top, orig=orig)
        when = datetime(2012, 3, 3, 10, 0)

        async def run(status="running", recorded=True):
            return (await conn.execute(
                text("INSERT INTO scan_runs (status, photos_recorded, finished_at)"
                     " VALUES (:s, :r, CASE WHEN :s = 'running' THEN NULL ELSE now() END) RETURNING id"),
                {"s": status, "r": recorded})).scalar_one()

        async def record(scan, asset_id, kind):
            await conn.execute(text("INSERT INTO scan_assets VALUES (:s, :a, :k)"),
                               {"s": scan, "a": asset_id, "k": kind})

        async def finish(scan, status):
            await conn.execute(
                text("UPDATE scan_runs SET status = :s, finished_at = now() WHERE id = :i"),
                {"s": status, "i": scan})

        s1 = await run()
        for key in ("a1", "a2", "both"):
            ids[key], _ = await asset(conn, top, f"{key}.jpg", when)
        ids["ho"], _ = await asset(conn, orig, "ho.jpg", when)
        ids["gone"], _ = await asset(conn, top, "gone.jpg", when, status="missing")
        for key in ("a1", "a2", "both", "ho", "gone"):
            await record(s1, ids[key], "added")
        await finish(s1, "completed")

        s2 = await run()
        ids["n1"], _ = await asset(conn, top, "n1.jpg", when)
        ids["c1"], _ = await asset(conn, top, "c1.jpg", when)
        await conn.execute(text("SET LOCAL session_replication_role = replica"))  # replaces_id is set once
        await conn.execute(text("UPDATE assets SET replaces_id = :r WHERE id = :c"),
                           {"r": ids["a2"], "c": ids["c1"]})
        await conn.execute(text("SET LOCAL session_replication_role = origin"))
        await record(s2, ids["n1"], "added")
        await record(s2, ids["c1"], "changed")
        await conn.execute(text("ALTER TABLE scan_assets DISABLE TRIGGER scan_assets_guard"))
        await record(s2, ids["both"], "changed")  # also added by S1
        await conn.execute(text("ALTER TABLE scan_assets ENABLE TRIGGER scan_assets_guard"))
        await finish(s2, "completed")
        await enqueue(conn, "make_previews", f"asset:{ids['n1']}", asset_id=ids["n1"])

        s3 = await run()
        ids["f1"], _ = await asset(conn, top, "f1.jpg", when)
        await record(s3, ids["f1"], "added")
        await finish(s3, "failed")

        s4 = await run(recorded=False)
        await finish(s4, "completed")
        ids.update(s1=s1, s2=s2, s3=s3, s4=s4)
    yield ids
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs"))
        await conn.execute(text("DELETE FROM scan_runs"))
        names = [ids[k] for k in KEYS]
        await conn.execute(text("UPDATE assets SET replaces_id = NULL WHERE id = ANY(CAST(:i AS bigint[]))"),
                           {"i": names})
        await conn.execute(text("DELETE FROM asset_files WHERE asset_id = ANY(CAST(:i AS bigint[]))"), {"i": names})
        await conn.execute(text("DELETE FROM assets WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": names})
        await conn.execute(text("DELETE FROM folders WHERE id = ANY(CAST(:i AS bigint[]))"),
                           {"i": [ids["orig"], ids["top"]]})


def H(users, name):
    return users[name][1]


def keys(world, items):
    back = {world[k]: k for k in KEYS}
    return sorted(back[i["id"]] for i in items)


async def found(client, world, users, user="ann", **found_by):
    flt = found_by.pop("flt", {})
    r = await client.post("/assets/query", headers=H(users, user), json={
        "filter": {"found_by_scans": found_by, **flt}, "limit": 500})
    assert r.status_code == 200, r.text
    return keys(world, r.json()["items"])


# ---- found_by_scans

# (name, found_by_scans, other filter conditions, exact photos)
SCENARIOS = [
    ("everything ever found", lambda w: dict(after=0, through=w["s3"]), {},
     ["a1", "a2", "both", "c1", "f1", "n1"]),
    ("added only", lambda w: dict(after=0, through=w["s3"], kind="added"), {},
     ["a1", "a2", "both", "f1", "n1"]),
    ("changed only: `both` was added too, so it is not changed", lambda w: dict(after=0, through=w["s3"], kind="changed"), {},
     ["c1"]),
    ("S1 alone", lambda w: dict(after=w["s1"] - 1, through=w["s1"]), {}, ["a1", "a2", "both"]),
    ("S2 alone: the changed row of `both` counts, its added row is outside", lambda w: dict(after=w["s1"], through=w["s2"]),
     {}, ["both", "c1", "n1"]),
    ("S2 changed", lambda w: dict(after=w["s1"], through=w["s2"], kind="changed"), {}, ["both", "c1"]),
    ("after S1", lambda w: dict(after=w["s1"], through=w["s3"]), {}, ["both", "c1", "f1", "n1"]),
    ("the failed scan alone", lambda w: dict(after=w["s2"], through=w["s3"]), {}, ["f1"]),
    ("the scan that recorded nothing", lambda w: dict(after=w["s3"], through=w["s4"]), {}, []),
    ("unknown scans are not an error", lambda w: dict(after=10**12, through=10**12 + 5), {}, []),
    ("only photos whose files are gone", lambda w: dict(after=0, through=w["s3"]), {"missing": True}, ["gone"]),
    ("combined with a folder", lambda w: dict(after=0, through=w["s3"]), {"folder_id": "@top"},
     ["a1", "a2", "both", "c1", "f1", "n1"]),
    ("combined with the hidden folder", lambda w: dict(after=0, through=w["s3"]), {"folder_id": "@orig"}, []),
]


@pytest.mark.parametrize("name,found_by,extra,expected", SCENARIOS, ids=[s[0] for s in SCENARIOS])
async def test_found_by_scans(client, users, world, name, found_by, extra, expected):
    flt = {k: (world[v[1:]] if isinstance(v, str) and v.startswith("@") else v) for k, v in extra.items()}
    for user in ("ann", "bob", "root"):  # the same for everyone; the admin's default also hides originals
        assert await found(client, world, users, user, flt=flt, **found_by(world)) == expected


async def test_found_by_scans_with_all_versions_for_the_admin(client, users, world):
    got = await found(client, world, users, "root", after=0, through=world["s3"], flt={"versions": "all"})
    assert got == ["a1", "a2", "both", "c1", "f1", "ho", "n1"]  # gone still needs `missing`
    r = await client.post("/assets/query", headers=H(users, "ann"),
                          json={"filter": {"versions": "all", "found_by_scans": {"through": 1}}})
    assert r.status_code == 403


async def test_found_by_scans_validation(client, users, world):
    for bad in ({"after": 5, "through": 5}, {"after": 9, "through": 5}, {"after": -1, "through": 5},
                {"through": 0}, {"after": 0}, {"through": 5, "kind": "moved"}, {"through": 5, "x": 1}):
        r = await client.post("/assets/query", headers=H(users, "ann"), json={"filter": {"found_by_scans": bad}})
        assert r.status_code == 422, bad
    ok = await client.post("/assets/query", headers=H(users, "ann"),
                           json={"filter": {"found_by_scans": {"through": world["s1"]}}})
    assert ok.status_code == 200  # after defaults to 0


async def test_found_by_scans_in_the_timeline_and_saved_views(client, users, world):
    flt = {"found_by_scans": {"after": 0, "through": world["s3"]}}
    r = await client.post("/assets/timeline", headers=H(users, "ann"), json={"filter": flt, "group_by": "year"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert sum(b["count"] for b in body["buckets"]) + body["undated_count"] == 6
    v = await client.post("/saved-views", headers=H(users, "ann"), json={"name": "scan found", "filter": flt})
    assert v.status_code == 201, v.text
    assert v.json()["filter"] == flt
    d = await client.delete(f"/saved-views/{v.json()['id']}", headers=H(users, "ann"), params={"revision": 1})
    assert d.status_code == 200


# ---- the report

async def report(client, users, user="ann", **params):
    r = await client.get("/scans/report", headers=H(users, user), params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def test_report_counts_equal_the_filter(client, users, world):
    s = world
    cases = [  # after -> (added, changed)
        (0, 5, 1),               # a1 a2 both f1 n1 | c1
        (s["s1"], 2, 2),         # n1 f1 | c1 both (S1's added row of `both` is outside)
        (s["s2"], 1, 0),         # f1
        (s["s3"], 0, 0),         # S4 recorded nothing
        (s["s4"], 0, 0),         # nothing above the newest finished scan
        (10**12, 0, 0),
    ]
    for after, added, changed in cases:
        r = await report(client, users, after=after)
        assert (r["photos_added"], r["photos_changed"]) == (added, changed), after
        assert r["after_scan_id"] == after and r["through_scan_id"] == s["s4"]
        if after < s["s4"]:  # the filter is 422 for an empty range
            fb = {"after": after, "through": s["s4"]}
            got_added = await found(client, world, users, kind="added", **fb)
            got_changed = await found(client, world, users, kind="changed", **fb)
            assert (len(got_added), len(got_changed)) == (added, changed), after


async def test_report_without_after_is_the_newest_scan(client, users, world):
    r = await report(client, users)
    assert (r["after_scan_id"], r["through_scan_id"]) == (world["s4"] - 1, world["s4"])
    assert (r["photos_added"], r["photos_changed"], r["photos_processing"]) == (0, 0, 0)
    assert r["running"] is None and r["queued"] is False and r["last_full_scan_at"].endswith("Z")


async def test_report_processing_counts_live_jobs_of_counted_photos(client, users, world, engine):
    r = await report(client, users, after=world["s1"])
    assert (r["photos_added"], r["photos_changed"], r["photos_processing"]) == (2, 2, 1)  # n1
    async with engine.begin() as conn:  # describe_image and write_xmp do not count; a failed job neither
        await enqueue(conn, "describe_image", f"asset:{world['f1']}", asset_id=world["f1"])
        await enqueue(conn, "write_xmp", f"asset:{world['c1']}", asset_id=world["c1"])
        await conn.execute(text("UPDATE jobs SET status = 'failed', finished_at = now()"
                                " WHERE job_type = 'make_previews'"))
    assert (await report(client, users, after=world["s1"]))["photos_processing"] == 0
    async with engine.begin() as conn:
        await enqueue(conn, "detect_faces", f"asset:{world['f1']}", asset_id=world["f1"])
        await enqueue(conn, "extract_metadata", f"asset:{world['c1']}", asset_id=world["c1"])
        await enqueue(conn, "derive_tags", f"asset:{world['ho']}", asset_id=world["ho"])  # not counted: hidden
    assert (await report(client, users, after=world["s1"]))["photos_processing"] == 2
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs"))


async def test_report_drops_photos_whose_files_go_missing(client, users, world, engine):
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE asset_files SET status = 'missing', missing_since = now()"
                                " WHERE asset_id = :a"), {"a": world["f1"]})
    r = await report(client, users, after=world["s2"])
    assert (r["photos_added"], r["photos_changed"]) == (0, 0)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE asset_files SET status = 'present', missing_since = NULL"
                                " WHERE asset_id = :a"), {"a": world["f1"]})
    assert (await report(client, users, after=world["s2"]))["photos_added"] == 1


async def test_report_rules(client, users, world):
    assert (await client.get("/scans/report")).status_code == 401
    for bad in ({"after": -1}, {"after": "x"}):
        assert (await client.get("/scans/report", headers=H(users, "ann"), params=bad)).status_code == 422
    assert (await report(client, users, "bob", after=0))["photos_added"] == 5  # any member


async def test_list_scans_counts(client, users, world):
    r = await client.get("/scans", headers=H(users, "root"), params={"limit": 4})
    assert r.status_code == 200
    got = {s["id"]: (s["photos_added"], s["photos_changed"]) for s in r.json()["items"]}
    assert got == {
        world["s4"]: (None, None),  # recorded nothing: unknown
        world["s3"]: (1, 0),  # f1
        world["s2"]: (1, 2),  # n1 | c1 both
        world["s1"]: (3, 0),  # a1 a2 both; the hidden original and the missing photo are not counted
    }
    assert (await client.get("/scans", headers=H(users, "ann"))).status_code == 403
    assert (await client.get(f"/scans/{world['s1']}/issues", headers=H(users, "ann"))).status_code == 403


# ---- starting a scan

async def test_members_start_only_a_whole_library_scan(client, users, world, engine):
    ann = H(users, "ann")
    for body in ({"folder_id": world["top"]}, {"allow_mass_missing": True},
                 {"folder_id": world["top"], "allow_mass_missing": True}, {"folder_id": 99999}):
        r = await client.post("/scans", headers=ann, json=body)
        assert (r.status_code, r.json()["code"]) == (403, "forbidden"), body
    assert (await client.post("/scans", headers=ann, json={"nope": 1})).status_code == 422
    assert (await client.post("/scans", json={})).status_code == 401
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM scan_runs WHERE status = 'running'"))).scalar() == 0

    ok = await client.post("/scans", headers=ann, json={"folder_id": None, "allow_mass_missing": False})
    assert ok.status_code == 202, ok.text
    scan = ok.json()
    assert scan["status"] == "running" and scan["folder_id"] is None
    async with engine.connect() as conn:
        by = (await conn.execute(text("SELECT started_by FROM scan_runs WHERE id = :i"), {"i": scan["id"]})).scalar()
    assert by == users["ann"][0]

    for who in ("bob", "root"):  # 409 for everyone, with the running scan
        again = await client.post("/scans", headers=H(users, who), json={})
        assert (again.status_code, again.json()["code"]) == (409, "already_running")
        assert again.json()["details"] == {"scan_id": scan["id"]}

    r = await report(client, users, "ann")
    assert r["running"]["id"] == scan["id"] and r["queued"] is False
    assert r["through_scan_id"] == world["s4"]  # the running scan is never inside a range

    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))
        await conn.execute(text("DELETE FROM scan_runs WHERE id = :i"), {"i": scan["id"]})


async def test_a_queued_scheduled_scan_is_a_conflict_without_scan_id(client, users, world, engine):
    async with engine.begin() as conn:
        await enqueue(conn, "scan_library", "library")  # as the weekly schedule does
    r = await client.post("/scans", headers=H(users, "bob"), json={})
    assert (r.status_code, r.json()["code"]) == (409, "already_running")
    assert r.json()["details"] == {"scan_id": None}
    rep = await report(client, users, "bob")
    assert rep["queued"] is True and rep["running"] is None
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))


async def test_the_admin_still_scans_a_folder(client, users, world, engine):
    r = await client.post("/scans", headers=H(users, "root"), json={"folder_id": world["top"], "allow_mass_missing": True})
    assert r.status_code == 202 and r.json()["folder_id"] == world["top"]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))
        await conn.execute(text("DELETE FROM scan_runs WHERE id = :i"), {"i": r.json()["id"]})


async def test_scan_changed_goes_to_everyone(client, users, world, engine):
    import asyncio
    import json

    got: list[dict] = []
    async with engine.connect() as conn:
        raw = await conn.get_raw_connection()
        driver = raw.driver_connection
        def on_event(*a):
            got.append(json.loads(a[3]))

        await driver.add_listener("mm_events", on_event)
        r = await client.post("/scans", headers=H(users, "ann"), json={})
        assert r.status_code == 202
        for _ in range(50):
            if got:
                break
            await asyncio.sleep(0.05)
        await driver.remove_listener("mm_events", on_event)
    assert [e["type"] for e in got] == ["scan.changed"]
    assert "audience" not in got[0] and got[0]["data"]["id"] == r.json()["id"]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))
        await conn.execute(text("DELETE FROM scan_runs WHERE id = :i"), {"i": r.json()["id"]})
