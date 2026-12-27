"""Source folders (docs/architecture.md, "Sources"): the routes, the folder browser, scans per source and
the two-source search scenarios.

Synthetic data only. The two-source scenarios (agents.md, section 8) use a fixed, invented library and
check the exact photos found; what a removed source hides, and that bringing it back shows the same
photos again, with everything people added. The existing single-library scenarios are in
test_search_scenarios.py and must stay as they are.

Library of the scenarios (tag "quokka" marks the searched photos):
  Photo library (the first source), folder Zoo2:   a1 a2 a3 (quokka)  a4 (no tag)  ab (quokka, also in Orchard)
  Orchard (a second source), folder Row1:          b1 b2 (quokka)  b3 (tag emu)  ab_copy (the same content as ab)
  Orchard, Row1/[Originals]:                       bo (quokka, hidden as an [Originals] copy)
  person Quokka Fan: confirmed on a1 and b1; set "Quokka Set": a1 and b1
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from backend.api.tests import aihelp
from backend.api.tests.test_assets import asset, folder
from backend.core import sources as src
from backend.core.jobs import enqueue

# ---------------------------------------------------------------- the text of a path (pure)

WINDOWS_OK = [
    (r"D:\Photos", r"D:\Photos"),
    (r"d:/Photos/2020/", r"d:\Photos\2020"),
    (r"D:\\Photos\\\\2020", r"D:\Photos\2020"),
    ("D:\\", "D:\\"),
    (r"\\nas\family\Pics", r"\\nas\family\Pics"),
    (r"//nas/family/Pics/", r"\\nas\family\Pics"),
    (r"\\?\UNC\nas\family\Pics", r"\\nas\family\Pics"),
    (r"\\?\D:\Photos", r"D:\Photos"),
]
WINDOWS_BAD = [
    "", "   ", "Photos", r"..\Photos", r"D:Photos", "D:", r"D:\a\..\b", r"D:\a\.\b", r"D:\a.\b", "D:\\a \\b",
    r"\\.\C:", r"\\?", r"\\nas", r"D:\a:b", "D:\\a\x01b", r"D:\a<b", r"\\nas\fam\x.", "\\\\",
]


@pytest.mark.parametrize("raw,want", WINDOWS_OK)
def test_windows_paths_are_made_absolute_and_plain(raw, want):
    assert src.parse_path(raw, windows=True).text == want


@pytest.mark.parametrize("raw", WINDOWS_BAD)
def test_windows_paths_that_are_refused(raw):
    with pytest.raises(src.SourcePathError) as exc:
        src.parse_path(raw, windows=True)
    assert exc.value.kind == "invalid"


def test_a_host_alone_is_only_for_browsing():
    assert src.parse_path(r"\\nas", windows=True, allow_host=True).host == "nas"
    with pytest.raises(src.SourcePathError):
        src.parse_path(r"\\nas", windows=True)


@pytest.mark.parametrize("raw,want", [("/share/Pics", "/share/Pics"), ("/share//Pics/", "/share/Pics"), ("/", "/")])
def test_linux_paths(raw, want):
    assert src.parse_path(raw, windows=False).text == want


@pytest.mark.parametrize("raw", ["share/Pics", "", "/a/../b", "/a/./b", "/a/\x00b"])
def test_linux_paths_that_are_refused(raw):
    with pytest.raises(src.SourcePathError):
        src.parse_path(raw, windows=False)


def test_path_keys():
    k = src.path_key
    assert k("D:\\", windows=True) == "d:"
    assert k("D:\\Photos\\", windows=True) == "d:/photos"
    assert k(r"\\NAS\Family\Pics", windows=True) == "//nas/family/pics"
    assert k("D:\\Fo\u0301to", windows=True) == k("D:\\F\u00f3to", windows=True)  # NFC
    assert k("/Share/Pics", windows=False) == "/Share/Pics"  # Linux keeps the case
    assert k("/Share/Pics", windows=False) != k("/share/pics", windows=False)
    assert src.contains("d:/photos", "d:/photos") and src.contains("d:/photos", "d:/photos/2020")
    assert not src.contains("d:/photos", "d:/photos2") and not src.contains("d:/photos/2020", "d:/photos")


# ---------------------------------------------------------------- helpers


def _real(path, *more) -> str:
    """The real path, joined with `more` (a plain function: blocking calls stay out of async tests)."""
    return os.path.join(os.path.realpath(path), *more)


def _same_path(a, b) -> bool:
    return os.path.normcase(a) == os.path.normcase(os.path.realpath(b))


def _is_dir(path) -> bool:
    return os.path.isdir(path)


def H(users, name):
    return users[name][1]


@pytest.fixture(scope="module")
def disk(tmp_path_factory):
    """Folders on the server's disk: orchard and tree (with a hidden and a recycle folder)."""
    base = tmp_path_factory.mktemp("sources")
    for rel in ("orchard", "tree/alpha", "tree/Beta", "tree/.hidden", "tree/@Recycle", "tree/#recycle",
                "tree/$sys", "tree/gamma/sub", "other"):
        (base / rel).mkdir(parents=True)
    (base / "tree" / "file.txt").write_text("not a folder")
    return base


@pytest.fixture(scope="module", autouse=True)
async def clean_up(engine):
    yield
    async with engine.begin() as conn:
        extra = list((await conn.execute(text("SELECT id FROM sources WHERE output_dir <> ''"))).scalars())
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))
        await conn.execute(text("DELETE FROM scan_runs WHERE source_id = ANY(CAST(:s AS bigint[]))"), {"s": extra})
        await conn.execute(text("DELETE FROM fs_operations WHERE source_id = ANY(CAST(:s AS bigint[]))"), {"s": extra})
        await conn.execute(text("DELETE FROM asset_files WHERE source_id = ANY(CAST(:s AS bigint[]))"), {"s": extra})
        await conn.execute(text("DELETE FROM folders WHERE source_id = ANY(CAST(:s AS bigint[]))"), {"s": extra})
        await conn.execute(text("DELETE FROM sources WHERE id = ANY(CAST(:s AS bigint[]))"), {"s": extra})


async def first_source(engine) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT id FROM sources WHERE output_dir = ''"))).scalar_one()


async def no_jobs(engine):
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))


async def add(client, users, path, **body):
    return await client.post("/sources", headers=H(users, "root"), json={"path": str(path), **body})


# ---------------------------------------------------------------- the routes


async def test_only_the_admin_uses_the_source_routes(client, users, disk):
    ann = H(users, "ann")
    for r in (
        await client.get("/sources", headers=ann),
        await client.post("/sources", headers=ann, json={"path": str(disk)}),
        await client.patch("/sources/1", headers=ann, json={"revision": 1, "name": "x"}),
        await client.delete("/sources/1", headers=ann, params={"revision": 1}),
        await client.get("/server-folders", headers=ann),
    ):
        assert (r.status_code, r.json()["code"]) == (403, "forbidden")
    assert (await client.get("/sources")).status_code == 401


async def _first_source_year_folders(engine, on: bool) -> None:
    """The test worlds put photos in any folder, so the first source takes everything there (conftest);
    the tests of its own year rule switch it on for their length."""
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE sources SET scope = :s, first_year = :y WHERE id = 1"),
                           {"s": "year_folders" if on else "everything", "y": 1997 if on else None})


async def test_the_first_source_is_the_photo_library(client, users, engine, settings):
    await _first_source_year_folders(engine, True)
    try:
        r = await client.get("/sources", headers=H(users, "root"))
    finally:
        await _first_source_year_folders(engine, False)
    [first] = [s for s in r.json()["items"] if s["scope"] == "year_folders"]
    assert (first["name"], first["first_year"], first["removed_at"]) == ("Photo library", 1997, None)
    # the server made MM_LIBRARY_ROOT canonical at start
    assert first["path"] and _same_path(first["path"], settings.library_root)
    assert first["root_folder_id"] and first["watched"] in (True, False)


async def test_create_a_source_and_what_it_queues(client, users, engine, disk):
    app = client._transport.app
    sub = app.state.hub.subscribe(users["ann"][0], False)
    r = await add(client, users, disk / "orchard", name="  Orchard  ")
    try:
        assert r.status_code == 201, r.text
        s = r.json()
        assert (s["name"], s["scope"], s["first_year"], s["restored"], s["removed_at"]) == (
            "Orchard", "everything", None, False, None)
        assert _same_path(s["path"], disk / "orchard")
        assert s["root_folder_id"] and s["revision"] == 1 and s["last_full_scan_at"] is None
        async with engine.connect() as conn:
            job = (await conn.execute(text("SELECT job_type, dedupe_key, payload, created_by, status FROM jobs"
                                           " WHERE id = :i"), {"i": s["job_id"]})).one()
            root = (await conn.execute(text("SELECT source_id, parent_id, name FROM folders WHERE id = :i"),
                                       {"i": s["root_folder_id"]})).one()
            audit = (await conn.execute(text("SELECT action FROM audit_log WHERE entity_type = 'source'"
                                             " AND entity_id = :i"), {"i": s["id"]})).scalars().all()
        assert (job.job_type, job.dedupe_key, job.payload, job.created_by, job.status) == (
            "scan_library", f"source:{s['id']}", {"source_ids": [s["id"]]}, users["root"][0], "queued")
        assert tuple(root) == (s["id"], None, "")
        assert audit == ["source.add"]
        got = json.loads(await asyncio.wait_for(sub.queue.get(), 5))  # to everyone, with no path
        assert got["type"] == "source.changed" and got["data"] == {"source_id": s["id"], "change": "added"}
        assert str(disk) not in json.dumps(got)
        listed = {i["id"]: i for i in (await client.get("/sources", headers=H(users, "root"))).json()["items"]}
        assert listed[s["id"]]["available"] is True and listed[s["id"]]["name"] == "Orchard"
    finally:
        app.state.hub.unsubscribe(sub)
        await no_jobs(engine)


async def test_the_top_level_lists_each_source_by_name(client, users, engine):
    items = (await client.get("/folders", headers=H(users, "ann"))).json()["items"]
    assert [(f["name"], f["parent_id"], f["relative_path"]) for f in items] == [
        ("Orchard", None, ""), ("Photo library", None, "")]
    assert len({f["source_id"] for f in items}) == 2


async def test_refused_folders(client, users, engine, disk, settings):
    settings.library_root.mkdir(parents=True, exist_ok=True)
    first_path = (await client.get("/sources", headers=H(users, "root"))).json()["items"][0]["path"]

    async def code(path, **body):
        r = await add(client, users, path, **body)
        return r.status_code, r.json().get("code"), r.json().get("details")

    assert await code(disk / "nowhere") == (409, "path_unavailable", {"reason": "not_found"})
    assert await code(disk / "tree" / "file.txt") == (409, "path_unavailable", {"reason": "not_a_folder"})
    assert (await code("relative\\folder"))[:2] == (422, "validation_failed")
    assert (await code(str(disk / "orchard") + "\\..\\other"))[:2] == (422, "validation_failed")
    status, c, details = await code(disk / "orchard")  # the same folder, in other letters
    assert (status, c) == (409, "already_exists") and details["source_id"]
    if src.WINDOWS:
        assert (await code(str(disk / "orchard").upper()))[:2] == (409, "already_exists")  # NTFS ignores case
    (disk / "orchard" / "inner").mkdir(exist_ok=True)
    status, c, details = await code(disk / "orchard" / "inner")  # inside a source
    assert (status, c) == (409, "source_overlap") and details["source_id"]
    status, c, details = await code(disk)  # contains a source
    assert (status, c) == (409, "source_overlap") and details["source_id"]
    assert (await code(disk / "other", name="orchard"))[:3] == (409, "already_exists", {"field": "name"})
    assert (await code(disk / "other", name="x" * 101))[:2] == (422, "validation_failed")
    assert (await code(disk / "other", first_year=2000))[:2] == (422, "validation_failed")
    assert (await code(disk / "other", scope="year_folders", first_year=1700))[:2] == (422, "validation_failed")
    assert (await code(first_path))[:2] == (409, "already_exists")
    # the server's own folders
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "sub").mkdir(exist_ok=True)
    assert await code(settings.data_dir / "sub") == (409, "source_overlap", {"reserved": True})


async def test_scope_and_default_name_of_a_new_source(client, users, engine, disk):
    r = await add(client, users, disk / "other", scope="year_folders")
    assert r.status_code == 201, r.text
    s = r.json()
    assert (s["name"], s["scope"], s["first_year"]) == ("other", "year_folders", 1997)
    await no_jobs(engine)
    r = await client.patch(f"/sources/{s['id']}", headers=H(users, "root"),
                           json={"revision": s["revision"], "scope": "everything"})
    assert r.status_code == 200, r.text
    u = r.json()
    assert (u["scope"], u["first_year"], u["revision"], u["job_id"]) == ("everything", None, 2, u["job_id"])
    assert u["job_id"] is not None  # a scan is queued after a new scope
    r = await client.patch(f"/sources/{s['id']}", headers=H(users, "root"),
                           json={"revision": 2, "first_year": 2000})  # the scope is everything now
    assert r.status_code == 422
    await no_jobs(engine)


async def test_update_rename_revision_and_conflicts(client, users, engine, disk):
    admin = H(users, "root")
    items = (await client.get("/sources", headers=admin)).json()["items"]
    mine = next(s for s in items if s["name"] == "other")
    r = await client.patch(f"/sources/{mine['id']}", headers=admin, json={"revision": mine["revision"] + 5, "name": "x"})
    assert (r.status_code, r.json()["code"]) == (409, "revision_conflict")
    assert (await client.patch(f"/sources/{mine['id']}", headers=admin, json={"revision": mine["revision"]})).status_code == 422
    assert (await client.patch("/sources/999999", headers=admin, json={"revision": 1, "name": "x"})).status_code == 404
    r = await client.patch(f"/sources/{mine['id']}", headers=admin,
                           json={"revision": mine["revision"], "name": "ORCHARD"})  # taken, ignoring case
    assert (r.status_code, r.json()["code"], r.json()["details"]) == (409, "already_exists", {"field": "name"})
    r = await client.patch(f"/sources/{mine['id']}", headers=admin,
                           json={"revision": mine["revision"], "name": "Meadow"})
    assert r.status_code == 200 and r.json()["name"] == "Meadow" and r.json()["job_id"] is None  # no scan for a name
    # a path that overlaps another source
    r = await client.patch(f"/sources/{mine['id']}", headers=admin,
                           json={"revision": r.json()["revision"], "path": str(disk / "orchard")})
    assert (r.status_code, r.json()["code"]) == (409, "already_exists")
    # a scan queued for the source blocks a new scope
    async with engine.begin() as conn:
        await enqueue(conn, "scan_library", f"source:{mine['id']}", payload={"source_ids": [mine["id"]]})
    rev = (await client.get("/sources", headers=admin)).json()["items"]
    rev = next(s for s in rev if s["id"] == mine["id"])["revision"]
    r = await client.patch(f"/sources/{mine['id']}", headers=admin,
                           json={"revision": rev, "scope": "year_folders"})
    assert (r.status_code, r.json()["code"]) == (409, "already_running")
    await no_jobs(engine)


async def test_a_new_path_for_the_same_photos(client, users, engine, disk):
    admin = H(users, "root")
    mine = next(s for s in (await client.get("/sources", headers=admin)).json()["items"] if s["name"] == "Meadow")
    (disk / "moved").mkdir(exist_ok=True)
    r = await client.patch(f"/sources/{mine['id']}", headers=admin,
                           json={"revision": mine["revision"], "path": str(disk / "moved") + os.sep})
    assert r.status_code == 200, r.text
    moved = r.json()
    assert _same_path(moved["path"], disk / "moved")
    assert moved["id"] == mine["id"] and moved["job_id"] is not None and moved["root_folder_id"] == mine["root_folder_id"]
    r = await client.patch(f"/sources/{mine['id']}", headers=admin,  # the same folder again: nothing changes
                           json={"revision": moved["revision"], "path": str(disk / "moved")})
    assert r.status_code == 200 and r.json()["revision"] == moved["revision"] and r.json()["job_id"] is None
    await no_jobs(engine)


async def test_remove_hides_and_adding_the_folder_again_brings_it_back(client, users, engine, disk):
    admin = H(users, "root")
    app = client._transport.app
    sub = app.state.hub.subscribe(users["ann"][0], False)
    items = (await client.get("/sources", headers=admin)).json()["items"]
    orch = next(s for s in items if s["name"] == "Orchard")
    try:
        async with engine.begin() as conn:  # the scan queued at creation is not finished
            await enqueue(conn, "scan_library", f"source:{orch['id']}", payload={"source_ids": [orch["id"]]})
        r = await client.delete(f"/sources/{orch['id']}", headers=admin, params={"revision": orch["revision"]})
        assert (r.status_code, r.json()["code"]) == (409, "already_running")
        await no_jobs(engine)
        r = await client.delete(f"/sources/{orch['id']}", headers=admin, params={"revision": orch["revision"] + 9})
        assert (r.status_code, r.json()["code"]) == (409, "revision_conflict")
        r = await client.delete(f"/sources/{orch['id']}", headers=admin, params={"revision": orch["revision"]})
        assert r.status_code == 200 and r.json()["removed_at"] and r.json()["available"] is False
        kinds = [json.loads(await asyncio.wait_for(sub.queue.get(), 5)) for _ in range(2)]
        assert [(k["type"], k["data"]) for k in kinds] == [
            ("source.changed", {"source_id": orch["id"], "change": "removed"}), ("resync", {"reason": "source"})]
        items = (await client.get("/sources", headers=admin)).json()["items"]
        assert items[-1]["id"] == orch["id"] and items[-1]["removed_at"]  # removed ones come last
        top = (await client.get("/folders", headers=H(users, "ann"))).json()["items"]
        assert [f["name"] for f in top if f["source_id"] == orch["id"]] == []
        r = await client.get("/folders", headers=H(users, "ann"), params={"parent_id": orch["root_folder_id"]})
        assert r.status_code == 404  # the folders of a removed source do not exist
        assert (await client.patch(f"/sources/{orch['id']}", headers=admin,
                                   json={"revision": 9, "name": "x"})).status_code == 404
        assert (await client.delete(f"/sources/{orch['id']}", headers=admin,
                                    params={"revision": 9})).status_code == 404
        # the folder of a removed source may be inside a new source; then it cannot come back
        r = await add(client, users, disk, name="Whole disk")  # holds Meadow, a source in use
        assert (r.status_code, r.json()["code"]) == (409, "source_overlap")
        # adding the same folder again: the same row, with its old name
        r = await add(client, users, str(disk / "orchard").upper() if src.WINDOWS else disk / "orchard")
        assert r.status_code == 200, r.text
        back = r.json()
        assert (back["id"], back["name"], back["restored"], back["removed_at"]) == (orch["id"], "Orchard", True, None)
        assert back["root_folder_id"] == orch["root_folder_id"] and back["job_id"] is not None
        got = [json.loads(await asyncio.wait_for(sub.queue.get(), 5)) for _ in range(2)]
        assert ("source.changed", {"source_id": orch["id"], "change": "restored"}) in [
            (g["type"], g.get("data")) for g in got]
        assert ("resync", {"reason": "source"}) in [(g["type"], g.get("data")) for g in got]
    finally:
        app.state.hub.unsubscribe(sub)
        await no_jobs(engine)


async def test_status_names_the_sources_that_cannot_be_read(client, users, engine, disk, settings):
    app = client._transport.app
    admin = H(users, "root")
    r = await add(client, users, disk / "tree" / "gamma")
    assert r.status_code == 201, r.text
    s = r.json()
    await no_jobs(engine)
    settings.library_root.mkdir(parents=True, exist_ok=True)
    app.state.status.invalidate(await first_source(engine))
    status = (await client.get("/status", headers=H(users, "ann"))).json()
    assert status["unavailable_source_ids"] == [] and status["library_available"] is True
    os.rmdir(disk / "tree" / "gamma" / "sub")
    os.rmdir(disk / "tree" / "gamma")
    app.state.status.invalidate(s["id"])
    status = (await client.get("/status", headers=H(users, "ann"))).json()
    assert status["unavailable_source_ids"] == [s["id"]] and status["library_available"] is False
    listed = {i["id"]: i for i in (await client.get("/sources", headers=admin)).json()["items"]}
    assert listed[s["id"]]["available"] is False
    (disk / "tree" / "gamma" / "sub").mkdir(parents=True)  # back again
    app.state.status.invalidate(s["id"])
    status = (await client.get("/status", headers=H(users, "ann"))).json()
    assert status["unavailable_source_ids"] == [] and status["library_available"] is True
    await client.delete(f"/sources/{s['id']}", headers=admin, params={"revision": s["revision"]})
    status = (await client.get("/status", headers=H(users, "ann"))).json()
    assert status["unavailable_source_ids"] == []  # a removed source is not counted


async def test_a_pending_file_operation_stops_removing_and_moving_a_source(client, users, engine, disk):
    admin = H(users, "root")
    (disk / "pend").mkdir(exist_ok=True)
    (disk / "pend2").mkdir(exist_ok=True)
    s = (await add(client, users, disk / "pend")).json()
    await no_jobs(engine)
    async with engine.begin() as conn:
        op = (await conn.execute(text(
            "INSERT INTO fs_operations (source_id, operation, dest_path, requested_by) VALUES"
            " (:s, 'create_folder', 'Pending', :u) RETURNING id"), {"s": s["id"], "u": users["root"][0]})).scalar_one()
    r = await client.delete(f"/sources/{s['id']}", headers=admin, params={"revision": s["revision"]})
    assert (r.status_code, r.json()["code"]) == (409, "conflict")
    r = await client.patch(f"/sources/{s['id']}", headers=admin,
                           json={"revision": s["revision"], "path": str(disk / "pend2")})
    assert (r.status_code, r.json()["code"]) == (409, "conflict")
    r = await client.patch(f"/sources/{s['id']}", headers=admin, json={"revision": s["revision"], "name": "Pend"})
    assert r.status_code == 200  # a new name is no move
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE fs_operations SET status = 'done', finished_at = now() WHERE id = :i"), {"i": op})
    r = await client.delete(f"/sources/{s['id']}", headers=admin, params={"revision": r.json()["revision"]})
    assert r.status_code == 200


# ---------------------------------------------------------------- the folder browser


async def browse(client, users, path=None):
    return await client.get("/server-folders", headers=H(users, "root"), params={} if path is None else {"path": path})


async def test_browse_lists_folders_only_without_hidden_ones(client, users, disk, monkeypatch):
    r = await browse(client, users, str(disk / "tree"))
    assert r.status_code == 200, r.text
    b = r.json()
    assert [i["name"] for i in b["items"]] == ["alpha", "Beta", "gamma"]  # sorted ignoring case; no file, no
    # .hidden, @Recycle, #recycle or $sys
    assert b["truncated"] is False and _same_path(b["parent_path"], disk)
    assert {i["kind"] for i in b["items"]} == {"folder"}
    assert b["items"][0]["can_add"] is True and b["items"][0]["reason"] is None
    assert _same_path(b["items"][2]["path"], _real(disk / "tree", "gamma"))
    # what can be added
    r = await browse(client, users, str(disk))
    by_name = {i["name"]: i for i in r.json()["items"]}
    assert by_name["orchard"]["can_add"] is False and by_name["orchard"]["reason"] == "is_source"
    assert by_name["orchard"]["source_id"]
    assert by_name["tree"]["can_add"] is True
    r = await browse(client, users, str(disk / "orchard"))
    assert r.json()["items"] == [{"name": "inner", "path": _real(disk / "orchard", "inner"),
                                  "kind": "folder", "can_add": False, "reason": "inside_source",
                                  "source_id": by_name["orchard"]["source_id"], "removed_source_id": None}]
    monkeypatch.setattr(src, "MAX_ENTRIES", 2)
    b = (await browse(client, users, str(disk / "tree"))).json()
    assert len(b["items"]) == 2 and b["truncated"] is True


async def test_browse_marks_a_folder_that_brings_a_removed_source_back_and_a_reserved_one(
        client, users, engine, disk, settings):
    admin = H(users, "root")
    r = await add(client, users, disk / "tree" / "alpha")
    s = r.json()
    await no_jobs(engine)
    await client.delete(f"/sources/{s['id']}", headers=admin, params={"revision": s["revision"]})
    items = (await browse(client, users, str(disk / "tree"))).json()["items"]
    alpha = next(i for i in items if i["name"] == "alpha")
    assert (alpha["can_add"], alpha["removed_source_id"]) == (True, s["id"])
    r = await browse(client, users, str(settings.data_dir.parent))
    data = next(i for i in r.json()["items"] if i["name"] == settings.data_dir.name)
    assert (data["can_add"], data["reason"]) == (False, "reserved")


async def test_browse_errors(client, users, disk):
    r = await browse(client, users, str(disk / "nowhere"))
    assert (r.status_code, r.json()["code"], r.json()["details"]) == (409, "path_unavailable", {"reason": "not_found"})
    r = await browse(client, users, str(disk / "tree" / "file.txt"))
    assert (r.status_code, r.json()["details"]["reason"]) == (409, "not_a_folder")
    assert (await browse(client, users, "relative")).status_code == 422
    assert (await browse(client, users, "x")).status_code == 422  # shorter than a path can be


async def test_browse_with_no_path_gives_the_starting_points(client, users):
    r = await browse(client, users)
    assert r.status_code == 200
    b = r.json()
    assert b["path"] is None and b["parent_path"] is None and b["items"]
    assert all(i["kind"] in ("drive", "network_drive", "share", "folder") and i["path"] for i in b["items"])


async def test_a_listing_that_takes_too_long_is_a_timeout(client, users, disk, monkeypatch):
    import time

    def slow(*a, **k):
        time.sleep(1)
        return {}

    monkeypatch.setattr(src, "LIMIT_SECONDS", 0.2)
    monkeypatch.setattr(src, "list_folders", slow)
    r = await browse(client, users, str(disk))
    assert (r.status_code, r.json()["details"]) == (409, {"reason": "timeout"})


# ---------------------------------------------------------------- scans of sources


async def finish_all_scans(engine):
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE scan_runs SET status = 'completed', finished_at = now()"
                                " WHERE status = 'running'"))
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))


async def test_start_scan_of_one_source_or_every_source(client, users, engine, disk):
    admin, ann = H(users, "root"), H(users, "ann")
    await finish_all_scans(engine)
    first = await first_source(engine)
    orch = next(s for s in (await client.get("/sources", headers=admin)).json()["items"] if s["name"] == "Orchard")
    # one whole source (a member may)
    r = await client.post("/scans", headers=ann, json={"source_id": orch["id"]})
    assert r.status_code == 202 and r.json()["source_id"] == orch["id"] and r.json()["folder_id"] is None
    async with engine.connect() as conn:
        job = (await conn.execute(text("SELECT dedupe_key, payload FROM jobs WHERE job_type = 'scan_library'"))).one()
    assert (job.dedupe_key, job.payload) == (f"source:{orch['id']}", {"scan_run_id": r.json()["id"]})
    r2 = await client.post("/scans", headers=ann, json={})  # a scan job is queued: no other starts
    assert (r2.status_code, r2.json()["code"]) == (409, "already_running")
    assert r2.json()["details"] == {"scan_id": r.json()["id"]}  # that scan has a running row
    await finish_all_scans(engine)
    # every source: the first now, the others by the job
    r = await client.post("/scans", headers=ann, json={})
    assert r.status_code == 202 and r.json()["source_id"] == first
    async with engine.connect() as conn:
        job = (await conn.execute(text("SELECT dedupe_key, payload FROM jobs WHERE job_type = 'scan_library'"))).one()
        others = list((await conn.execute(text("SELECT id FROM sources WHERE removed_at IS NULL AND id <> :f"
                                               " ORDER BY id"), {"f": first})).scalars())
    assert job.dedupe_key == "library" and job.payload == {"scan_run_id": r.json()["id"], "source_ids": others}
    await finish_all_scans(engine)


async def test_start_scan_errors(client, users, engine, disk):
    admin, ann = H(users, "root"), H(users, "ann")
    await finish_all_scans(engine)
    items = (await client.get("/sources", headers=admin)).json()["items"]
    orch = next(s for s in items if s["name"] == "Orchard")
    first = await first_source(engine)
    removed = next(s for s in items if s["removed_at"])
    r = await client.post("/scans", headers=ann, json={"source_id": orch["id"], "folder_id": orch["root_folder_id"]})
    assert (r.status_code, r.json()["code"]) == (403, "forbidden")  # a member scans whole sources only
    assert (await client.post("/scans", headers=ann, json={"allow_mass_missing": True})).status_code == 403
    r = await client.post("/scans", headers=admin, json={"source_id": first, "folder_id": orch["root_folder_id"]})
    assert (r.status_code, r.json()["code"]) == (422, "validation_failed")
    assert (await client.post("/scans", headers=admin, json={"source_id": 999999})).status_code == 404
    assert (await client.post("/scans", headers=admin, json={"source_id": removed["id"]})).status_code == 404
    folder_of_removed = removed["root_folder_id"]
    assert (await client.post("/scans", headers=admin, json={"folder_id": folder_of_removed})).status_code == 404
    r = await client.post("/scans", headers=admin, json={"folder_id": orch["root_folder_id"]})
    assert r.status_code == 202 and r.json()["source_id"] == orch["id"] and r.json()["folder_id"] == orch["root_folder_id"]
    await finish_all_scans(engine)
    r = await client.get("/scans", headers=admin, params={"source_id": orch["id"]})
    assert {s["source_id"] for s in r.json()["items"]} == {orch["id"]} and r.json()["items"]


async def test_a_source_without_a_path_cannot_be_scanned(client, users, engine):
    # only the first source may have no path (the database checks); it is cleared for this test
    first = await first_source(engine)
    async with engine.begin() as conn:
        row = (await conn.execute(text("SELECT path, path_key FROM sources WHERE id = :i"), {"i": first})).one()
        await conn.execute(text("UPDATE sources SET path = NULL, path_key = NULL WHERE id = :i"), {"i": first})
    try:
        r = await client.post("/scans", headers=H(users, "root"), json={"source_id": first})
        assert (r.status_code, r.json()["code"]) == (409, "library_unavailable")
        names = [f["name"] for f in (await client.get("/folders", headers=H(users, "ann"))).json()["items"]]
        assert "Photo library" not in names  # not listed until it has a path
        status = (await client.get("/status", headers=H(users, "ann"))).json()
        assert first in status["unavailable_source_ids"]
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE sources SET path = :p, path_key = :k WHERE id = :i"),
                               {"p": row.path, "k": row.path_key, "i": first})
    assert (await client.get("/status", headers=H(users, "ann"))).status_code == 200


async def test_the_weekly_schedule_counts_per_source(client, users, engine):
    from backend.core.scans import queue_scheduled_scan

    admin = H(users, "root")
    await finish_all_scans(engine)
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM scan_runs"))
    items = [s for s in (await client.get("/sources", headers=admin)).json()["items"] if not s["removed_at"]]
    first = await first_source(engine)
    others = sorted(s["id"] for s in items if s["id"] != first)
    assert others  # at least Orchard (and Meadow)
    async with engine.begin() as conn:  # the first source finished a whole scan 1 day ago
        await conn.execute(text("INSERT INTO scan_runs (source_id, status, started_at, finished_at)"
                                " VALUES (:s, 'completed', now() - interval '1 day', now() - interval '1 day')"),
                           {"s": first})
    async with engine.begin() as conn:
        assert await queue_scheduled_scan(conn, 7) is True
    async with engine.connect() as conn:
        job = (await conn.execute(text("SELECT dedupe_key, payload FROM jobs WHERE job_type = 'scan_library'"))).one()
    assert (job.dedupe_key, job.payload) == ("library", {"source_ids": others})  # due sources only, in ID order
    async with engine.begin() as conn:
        assert await queue_scheduled_scan(conn, 7) is False  # one live job is never enqueued onto
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))
        for s in others:  # a failed scan started 2 hours ago holds a source back for a day
            await conn.execute(text("INSERT INTO scan_runs (source_id, status, started_at, finished_at, error)"
                                    " VALUES (:s, 'failed', now() - interval '2 hours', now() - interval '2 hours',"
                                    " 'library_unavailable')"), {"s": s})
        assert await queue_scheduled_scan(conn, 7) is False
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM scan_runs"))
        await conn.execute(text("DELETE FROM jobs WHERE job_type = 'scan_library'"))


# ---------------------------------------------------------------- two-source scenarios


KEYS = ("a1", "a2", "a3", "a4", "ab", "b1", "b2", "b3", "bo")


@pytest.fixture(scope="module")
async def world(engine, users, disk, client):
    """Photo library and Orchard with the invented photos above, a person, a set and two scans."""
    await aihelp.wipe(engine)
    await finish_all_scans(engine)
    admin = H(users, "root")
    orch = next(s for s in (await client.get("/sources", headers=admin)).json()["items"] if s["name"] == "Orchard")
    first = await first_source(engine)
    ids: dict = {"orch": orch["id"], "orch_root": orch["root_folder_id"], "first": first}
    when = datetime(2013, 5, 5, 12, 0)
    async with engine.begin() as conn:
        root1 = (await conn.execute(text("SELECT id FROM folders WHERE source_id = :s AND parent_id IS NULL"),
                                    {"s": first})).scalar_one()
        ids["root1"] = root1
        zoo = ids["zoo"] = await folder(conn, root1, "Zoo2")
        row1 = ids["row1"] = await folder(conn, orch["root_folder_id"], "Row1")
        orig = ids["orig"] = await folder(conn, row1, "[Originals]")
        for key in ("a1", "a2", "a3", "a4", "ab"):
            ids[key], _ = await asset(conn, zoo, f"{key}.jpg", when)
        for key in ("b1", "b2", "b3"):
            ids[key], _ = await asset(conn, row1, f"{key}.jpg", when)
        ids["bo"], _ = await asset(conn, orig, "bo.jpg", when)
        await conn.execute(text("INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)"
                                " SELECT :a, id, relative_path, 'ab_copy.jpg', 100, 1 FROM folders WHERE id = :f"),
                           {"a": ids["ab"], "f": row1})
        await conn.execute(text("INSERT INTO tags (name) VALUES ('quokka'), ('emu')"))
        ids["quokka"] = (await conn.execute(text("SELECT id FROM tags WHERE name = 'quokka'"))).scalar_one()
        emu = (await conn.execute(text("SELECT id FROM tags WHERE name = 'emu'"))).scalar_one()
        for key in ("a1", "a2", "a3", "ab", "b1", "b2", "bo"):
            await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status)"
                                    " VALUES (:a, :t, 'rule', 'auto')"), {"a": ids[key], "t": ids["quokka"]})
        await conn.execute(text("INSERT INTO asset_tags (asset_id, tag_id, source, status)"
                                " VALUES (:a, :t, 'rule', 'auto')"), {"a": ids["b3"], "t": emu})
        ids["set"] = (await conn.execute(
            text("INSERT INTO sets (owner_id, name) VALUES (:o, 'Quokka Set') RETURNING id"),
            {"o": users["ann"][0]})).scalar_one()
        for pos, key in enumerate(("a1", "b1"), 1):
            await conn.execute(text("INSERT INTO set_items (set_id, asset_id, position, added_by)"
                                    " VALUES (:s, :a, :p, :u)"),
                               {"s": ids["set"], "a": ids[key], "p": pos, "u": users["ann"][0]})
        # two scans, each found the photos of its own source (only a running scan records photos)
        for name, source, keys in (("s1", first, ("a1", "a2", "a3", "a4", "ab")), ("s2", orch["id"], ("b1", "b2", "b3", "bo"))):
            ids[name] = (await conn.execute(
                text("INSERT INTO scan_runs (source_id) VALUES (:s) RETURNING id"), {"s": source})).scalar_one()
            for key in keys:
                await conn.execute(text("INSERT INTO scan_assets VALUES (:r, :a, 'added')"), {"r": ids[name], "a": ids[key]})
            await conn.execute(text("UPDATE scan_runs SET status = 'completed', finished_at = now() WHERE id = :i"),
                               {"i": ids[name]})
    model = await aihelp.make_model(engine, "face", aihelp.FACE_MODEL)
    ids["fan"] = await aihelp.make_person(engine, "Quokka Fan", users["ann"][0])
    for n, key in enumerate(("a1", "b1")):
        await aihelp.make_face(engine, ids[key], model, aihelp.unit(512, (n, 1.0)), person=ids["fan"],
                               status="confirmed", user_id=users["ann"][0])
    yield ids
    async with engine.begin() as conn:
        mine = [ids[k] for k in KEYS]
        await conn.execute(text("DELETE FROM scan_runs WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": [ids["s1"], ids["s2"]]})
        await conn.execute(text("DELETE FROM sets WHERE id = :i"), {"i": ids["set"]})
        await conn.execute(text("DELETE FROM asset_tags WHERE asset_id = ANY(CAST(:i AS bigint[]))"), {"i": mine})
        await conn.execute(text("DELETE FROM tags WHERE name IN ('quokka', 'emu')"))
        await conn.execute(text("DELETE FROM asset_files WHERE asset_id = ANY(CAST(:i AS bigint[]))"), {"i": mine})
        await conn.execute(text("DELETE FROM assets WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": mine})
        await conn.execute(text("DELETE FROM folders WHERE id IN (:o, :r, :z)"), {"o": ids["orig"], "r": ids["row1"], "z": ids["zoo"]})
    await aihelp.wipe(engine)


def keys_of(world, items):
    back = {world[k]: k for k in KEYS}
    return sorted(back[i["id"]] for i in items if i["id"] in back)


async def found(client, users, world, flt, user="ann"):
    r = await client.post("/assets/query", headers=H(users, user), json={"filter": flt, "limit": 500})
    assert r.status_code == 200, r.text
    return keys_of(world, r.json()["items"])


async def searched(client, users, world, query="quokka"):
    r = await client.post("/search", headers=H(users, "ann"), json={"query": query, "limit": 500})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    return sorted(keys_of(world, [i["asset"] for i in items])), r.json()["total"]


async def set_removed(client, users, world, removed: bool):
    admin = H(users, "root")
    cur = next(s for s in (await client.get("/sources", headers=admin)).json()["items"] if s["id"] == world["orch"])
    await no_jobs(client._transport.app.state.engine)
    if removed:
        r = await client.delete(f"/sources/{cur['id']}", headers=admin, params={"revision": cur["revision"]})
        assert r.status_code == 200, r.text
    else:
        r = await add(client, users, cur["path"])
        assert r.status_code == 200 and r.json()["restored"] is True, r.text
    await no_jobs(client._transport.app.state.engine)


async def test_scenario_search_finds_the_photos_of_both_sources(client, users, world):
    assert await searched(client, users, world) == (["a1", "a2", "a3", "ab", "b1", "b2"], 6)  # bo: [Originals]
    assert await found(client, users, world, {"tag_ids": [world["quokka"]]}) == ["a1", "a2", "a3", "ab", "b1", "b2"]
    assert await found(client, users, world, {"folder_id": world["orch_root"]}) == ["ab", "b1", "b2", "b3"]
    assert await found(client, users, world, {"folder_id": world["root1"], "tag_ids": [world["quokka"]]}) == [
        "a1", "a2", "a3", "ab"]
    assert await found(client, users, world, {"folder_id": world["zoo"]}) == ["a1", "a2", "a3", "a4", "ab"]
    assert await found(client, users, world, {"set_id": world["set"]}) == ["a1", "b1"]
    assert await found(client, users, world, {"person_ids": [world["fan"]]}) == ["a1", "b1"]


async def test_scenario_a_removed_source_hides_its_photos_and_adding_it_again_shows_them(client, users, world, engine):
    ann = H(users, "ann")
    await set_removed(client, users, world, True)
    try:
        assert await searched(client, users, world) == (["a1", "a2", "a3", "ab"], 4)
        assert await found(client, users, world, {"tag_ids": [world["quokka"]]}) == ["a1", "a2", "a3", "ab"]
        assert await found(client, users, world, {"folder_id": world["orch_root"]}) == []
        assert await found(client, users, world, {"folder_id": world["row1"]}) == []
        assert await found(client, users, world, {"folder_id": world["zoo"]}) == ["a1", "a2", "a3", "a4", "ab"]
        assert await found(client, users, world, {"set_id": world["set"]}) == ["a1"]
        assert await found(client, users, world, {"person_ids": [world["fan"]]}) == ["a1"]
        assert await found(client, users, world, {"missing": True}) == []
        assert await found(client, users, world, {"undated": True}) == []
        # the photo in both sources stays, with the file of the source in use only
        ab = (await client.get(f"/assets/{world['ab']}", headers=ann)).json()
        assert [(f["source_id"], f["file_name"]) for f in ab["files"]] == [(world["first"], "ab.jpg")]
        assert (await client.get(f"/assets/{world['b1']}", headers=ann)).status_code == 404
        assert (await client.get(f"/assets/{world['b1']}/image", headers=ann, params={"variant": "thumb"})).status_code == 404
        # lists and counts
        dup = (await client.get("/duplicates", headers=ann, params={"limit": 500})).json()["items"]
        assert world["ab"] not in [i["asset"]["id"] for i in dup]  # one visible copy is not a duplicate
        tags = (await client.get("/tags", headers=ann, params={"q": "quokka"})).json()["items"]
        assert [t["asset_count"] for t in tags] == [4]
        person = (await client.get(f"/people/{world['fan']}", headers=ann)).json()
        assert (person["confirmed_count"], person["suggested_count"]) == (1, 0)
        # the report counts only what is shown
        rep = (await client.get("/scans/report", headers=ann, params={"after": world["s1"] - 1})).json()
        assert (rep["photos_added"], rep["by_source"]) == (5, [{"source_id": world["first"], "photos_added": 5,
                                                                "photos_changed": 0,
                                                                "videos_added": 0, "videos_changed": 0}])
        # members cannot touch it either
        r = await client.put(f"/assets/{world['b1']}/my-state", headers=ann, json={"rating": 3, "is_favourite": False})
        assert r.status_code == 404
    finally:
        await set_removed(client, users, world, False)
    # back: the same photos, with everything people added
    assert await searched(client, users, world) == (["a1", "a2", "a3", "ab", "b1", "b2"], 6)
    assert await found(client, users, world, {"folder_id": world["orch_root"]}) == ["ab", "b1", "b2", "b3"]
    assert await found(client, users, world, {"set_id": world["set"]}) == ["a1", "b1"]
    assert await found(client, users, world, {"person_ids": [world["fan"]]}) == ["a1", "b1"]
    ab = (await client.get(f"/assets/{world['ab']}", headers=ann)).json()
    assert sorted(f["file_name"] for f in ab["files"]) == ["ab.jpg", "ab_copy.jpg"]
    assert (await client.get(f"/assets/{world['b1']}", headers=ann)).status_code == 200
    dup = (await client.get("/duplicates", headers=ann, params={"limit": 500})).json()["items"]
    assert world["ab"] in [i["asset"]["id"] for i in dup]
    tags = (await client.get("/tags", headers=ann, params={"q": "quokka"})).json()["items"]
    assert [t["asset_count"] for t in tags] == [6]
    person = (await client.get(f"/people/{world['fan']}", headers=ann)).json()
    assert person["confirmed_count"] == 2


async def test_scenario_folder_totals_per_source(client, users, world):
    ann = H(users, "ann")
    top = {f["name"]: f for f in (await client.get("/folders", headers=ann)).json()["items"]}
    assert (top["Orchard"]["total_file_count"], top["Orchard"]["asset_count"], top["Orchard"]["folder_count"]) == (4, 0, 1)
    row1 = (await client.get("/folders", headers=ann, params={"parent_id": world["orch_root"]})).json()["items"]
    assert [(f["name"], f["asset_count"], f["total_file_count"]) for f in row1] == [("Row1", 4, 4)]  # [Originals] not counted
    lib = (await client.get("/folders", headers=ann, params={"parent_id": world["root1"]})).json()["items"]
    assert "Zoo2" in [f["name"] for f in lib]
    zoo = next(f for f in lib if f["name"] == "Zoo2")
    assert (zoo["asset_count"], zoo["total_file_count"], zoo["source_id"]) == (5, 5, world["first"])


async def test_scenario_scan_report_and_filter_by_source(client, users, world):
    ann = H(users, "ann")
    rep = (await client.get("/scans/report", headers=ann, params={"after": world["s1"] - 1})).json()
    assert (rep["through_scan_id"], rep["photos_added"], rep["photos_changed"]) == (world["s2"], 8, 0)  # bo is hidden
    assert rep["by_source"] == [
        {"source_id": world["first"], "photos_added": 5, "photos_changed": 0, "videos_added": 0, "videos_changed": 0},
        {"source_id": world["orch"], "photos_added": 3, "photos_changed": 0, "videos_added": 0, "videos_changed": 0}]
    span = {"after": world["s1"] - 1, "through": world["s2"]}
    assert await found(client, users, world, {"found_by_scans": span}) == ["a1", "a2", "a3", "a4", "ab", "b1", "b2", "b3"]
    assert await found(client, users, world, {"found_by_scans": {**span, "source_id": world["orch"]}}) == [
        "b1", "b2", "b3"]
    assert await found(client, users, world, {"found_by_scans": {**span, "source_id": world["first"]}}) == [
        "a1", "a2", "a3", "a4", "ab"]
    assert await found(client, users, world, {"found_by_scans": {**span, "source_id": world["first"],
                                                                 "kind": "changed"}}) == []
    assert await found(client, users, world, {"found_by_scans": {**span, "source_id": 999999}}) == []
    # last checked: the oldest, over the sources in use, of each one's newest completed whole scan; null
    # while one of them never completed one (Meadow has not)
    assert rep["last_full_scan_at"] is None
    eng = client._transport.app.state.engine
    async with eng.begin() as conn:
        lonely = list((await conn.execute(text(
            "SELECT id FROM sources s WHERE removed_at IS NULL AND NOT EXISTS (SELECT 1 FROM scan_runs r"
            " WHERE r.source_id = s.id AND r.folder_id IS NULL AND r.status = 'completed')"))).scalars())
        extra = [(await conn.execute(text(
            "INSERT INTO scan_runs (source_id, status, started_at, finished_at)"
            " VALUES (:s, 'completed', now(), now()) RETURNING id"), {"s": s})).scalar_one() for s in lonely]
    try:
        again = (await client.get("/scans/report", headers=ann, params={"after": world["s1"] - 1})).json()
        async with eng.connect() as conn:
            oldest = (await conn.execute(text(
                "SELECT min(last) FROM (SELECT (SELECT max(finished_at) FROM scan_runs r WHERE r.source_id = s.id"
                " AND r.folder_id IS NULL AND r.status = 'completed') AS last FROM sources s"
                " WHERE removed_at IS NULL) x"))).scalar_one()
        assert again["last_full_scan_at"] is not None and again["last_full_scan_at"].startswith(
            oldest.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S"))
    finally:
        async with eng.begin() as conn:
            await conn.execute(text("DELETE FROM scan_runs WHERE id = ANY(CAST(:i AS bigint[]))"), {"i": extra})


async def test_scenario_a_move_stays_inside_one_source(client, users, world, engine, settings):
    admin = H(users, "root")
    async with engine.connect() as conn:
        f = (await conn.execute(text("SELECT id, revision FROM asset_files WHERE asset_id = :a AND file_name = 'a1.jpg'"),
                                {"a": world["a1"]})).one()
    app = client._transport.app
    app.state.settings = settings.model_copy(update={"library_writable": True})
    try:
        r = await client.post("/file-moves", headers=admin,
                              json={"moves": [{"file_id": f.id, "revision": f.revision, "folder_id": world["row1"]}]})
        assert (r.status_code, r.json()["code"]) == (409, "other_source")
        r = await client.post("/folders", headers=admin, json={"parent_id": world["orch_root"], "name": "NewRow"})
        assert r.status_code in (201, 409)  # the folder is made in the source of its parent, if the disk allows
        if r.status_code == 201:
            assert r.json()["source_id"] == world["orch"]
            async with engine.connect() as conn:
                op = (await conn.execute(text("SELECT source_id FROM fs_operations ORDER BY id DESC LIMIT 1"))).scalar_one()
            assert op == world["orch"]
            assert _is_dir(_real(await _orchard_path(client, users, world), "NewRow"))
    finally:
        app.state.settings = settings
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM fs_operations"))
        await conn.execute(text("DELETE FROM fs_batches"))
        await conn.execute(text("DELETE FROM folders WHERE source_id = :s AND name = 'NewRow'"), {"s": world["orch"]})


async def _orchard_path(client, users, world):
    items = (await client.get("/sources", headers=H(users, "root"))).json()["items"]
    return next(s for s in items if s["id"] == world["orch"])["path"]


async def test_scenario_the_first_source_keeps_its_year_rule(client, users, world, settings, engine):
    admin = H(users, "root")
    await _first_source_year_folders(engine, True)
    app = client._transport.app
    app.state.settings = settings.model_copy(update={"library_writable": True})
    try:
        r = await client.post("/folders", headers=admin, json={"parent_id": world["root1"], "name": "NotAYear"})
        assert (r.status_code, r.json()["code"]) == (422, "validation_failed")  # a top-level folder must be a year
        r = await client.post("/folders", headers=admin, json={"parent_id": world["orch_root"], "name": "NotAYear"})
        assert r.status_code != 422  # an `everything` source takes any name
    finally:
        app.state.settings = settings
        await _first_source_year_folders(engine, False)


# ---------------------------------------------------------------- the answers carry what the schema requires


def _required(name):
    from pathlib import Path

    import yaml

    spec = yaml.safe_load((Path(__file__).parents[3] / "docs" / "openapi.yaml").read_text(encoding="utf-8"))
    schema = spec["components"]["schemas"][name]
    if "allOf" in schema:
        need = set()
        for part in schema["allOf"]:
            need |= set(spec["components"]["schemas"][part["$ref"].rsplit("/", 1)[1]]["required"]) if "$ref" in part \
                else set(part["required"])
        return need
    return set(schema["required"])


async def test_answers_have_every_required_key_of_the_schema(client, users, engine, disk):
    admin = H(users, "root")
    listed = (await client.get("/sources", headers=admin)).json()["items"]
    assert listed and all(_required("Source") <= set(s) for s in listed)
    (disk / "keys").mkdir(exist_ok=True)
    s = await add(client, users, disk / "keys")
    assert s.status_code == 201 and _required("SourceAdded") <= set(s.json())
    await no_jobs(engine)
    b = (await browse(client, users, str(disk / "tree"))).json()
    assert _required("ServerFolderList") <= set(b) and all(_required("ServerFolder") <= set(i) for i in b["items"])
    assert _required("Status") <= set((await client.get("/status", headers=admin)).json())
    top = (await client.get("/folders", headers=admin)).json()["items"]
    assert all(_required("Folder") <= set(f) for f in top)
    assert _required("ScanReport") <= set((await client.get("/scans/report", headers=admin)).json())
    scans = (await client.get("/scans", headers=admin)).json()["items"]
    assert all(_required("Scan") <= set(x) for x in scans)
    d = s.json()
    await client.delete(f"/sources/{d['id']}", headers=admin, params={"revision": d["revision"]})
