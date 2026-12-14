# ruff: noqa: E501
"""Undo and redo of file operations: moves, folder creation and removal, refusals, crashes, races.

Everything runs in temporary folders with synthetic images.
"""

from __future__ import annotations

import asyncio
import os

import blake3
import pytest
from sqlalchemy import text

from backend.sync import fsops, moves
from backend.sync.folderops import FolderRefused, create_folder
from backend.sync.moves import MoveRefused, MoveRequest, move_files, recover_pending
from backend.sync.scanner import ScanOptions, scan_library
from backend.sync.undo import UndoRefused, undo_batch

from .conftest import file_state, make_image, rows, scalar

pytestmark = pytest.mark.asyncio
OPT = ScanOptions(quiet_seconds=0)


class Crash(BaseException):
    """A process that dies: not caught by any `except Exception`."""


@pytest.fixture(autouse=True)
def _reset_hooks():
    moves.STEP_HOOK = None
    fsops.FORCE_LINK_FALLBACK = False
    yield
    moves.STEP_HOOK = None
    fsops.FORCE_LINK_FALLBACK = False


# ---------------------------------------------------------------- helpers


async def lib(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "05" / "a.jpg", 1)
    make_image(root / "2020" / "06" / "other.jpg", 2)
    make_image(root / "2020" / "07" / "third.jpg", 3)
    (root / "2020" / "05" / "a.jpg.xmp").write_text("<x/>")
    await scan_library(engine, settings, options=OPT)


async def fid(engine, path):
    return await scalar(engine, "SELECT id FROM folders WHERE relative_path = :p", p=path)


async def move(engine, settings, user_id, path, folder, new_name=None):
    """One move as its own batch. Returns the batch id."""
    r = (await rows(engine, "SELECT id, revision FROM asset_files WHERE relative_path = :p", p=path))[0]
    res = await move_files(
        engine,
        settings,
        [MoveRequest(r["id"], r["revision"], await fid(engine, folder), new_name)],
        requested_by=user_id,
    )
    assert res[0].status == "done", res
    return await scalar(engine, "SELECT batch_id FROM fs_operations WHERE id = :i", i=res[0].operation_id)


async def new_undo(engine, user_id, target):
    async with engine.begin() as c:
        return (
            await c.execute(
                text(
                    "INSERT INTO fs_batches (action, undoes_id, requested_by) VALUES ('undo', :t, :u) RETURNING id"
                ),
                {"t": target, "u": user_id},
            )
        ).scalar_one()


async def undo(engine, settings, user_id, target):
    ub = await new_undo(engine, user_id, target)
    return ub, await undo_batch(engine, settings, ub)


async def quiet_scan(engine, settings):
    s = await scan_library(engine, settings, options=OPT)
    assert (s.files_moved, s.files_added, s.files_missing, s.files_changed) == (0, 0, 0, 0)


async def path_of(engine, name):
    return await scalar(engine, "SELECT relative_path FROM asset_files WHERE file_name = :n", n=name)


async def ops(engine, batch):
    return await rows(
        engine,
        "SELECT id, operation, status, error_code, undoes_id, source_path, dest_path FROM fs_operations WHERE batch_id = :b ORDER BY id",
        b=batch,
    )


def codes(res):
    return [(r.status, r.error_code) for r in res]


# ---------------------------------------------------------------- move, undo, redo


async def test_move_undo_redo(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    before = file_state(root)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    after_move = file_state(root)
    assert after_move != before and (root / "2020" / "06" / "moved.jpg.xmp").exists()

    u1, res = await undo(engine, settings, user_id, b1)
    assert [(r.operation, r.status) for r in res] == [("move_file", "done")]
    assert file_state(root) == before  # bytes, sizes and times, sidecar included
    assert await path_of(engine, "a.jpg") == "2020/05/a.jpg"
    (reverse,) = await ops(engine, u1)
    original = (await ops(engine, b1))[0]
    assert reverse["undoes_id"] == original["id"] and (reverse["source_path"], reverse["dest_path"]) == (
        original["dest_path"],
        original["source_path"],
    )
    await quiet_scan(engine, settings)
    assert await undo_batch(engine, settings, u1) == []  # nothing left to do

    u2, res = await undo(engine, settings, user_id, u1)  # redo
    assert codes(res) == [("done", None)]
    assert file_state(root) == after_move
    assert await path_of(engine, "moved.jpg") == "2020/06/moved.jpg"
    await quiet_scan(engine, settings)
    assert await scalar(engine, "SELECT count(*) FROM fs_operations WHERE status = 'pending'") == 0
    assert await scalar(engine, "SELECT count(*) FROM assets") == 3


async def test_undo_walks_back_through_later_batches_newest_first(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    before = file_state(root)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    b2 = await move(engine, settings, user_id, "2020/06/moved.jpg", "2020/07")
    # The first batch cannot be undone while the file is somewhere else.
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("failed", "source_changed")]
    _, res = await undo(engine, settings, user_id, b2)
    assert codes(res) == [("done", None)]
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("done", None)]
    assert file_state(root) == before


async def test_one_batch_with_several_files_is_undone_newest_first(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    before = file_state(root)
    async with engine.begin() as c:
        jid = (
            await c.execute(
                text("SELECT enqueue_job('move_files', 'request:two', NULL, '{}', NULL, :u)"), {"u": user_id}
            )
        ).scalar_one()
        batch = (
            await c.execute(
                text("INSERT INTO fs_batches (action, job_id, requested_by) VALUES ('move', :j, :u) RETURNING id"),
                {"j": jid, "u": user_id},
            )
        ).scalar_one()
    reqs = []
    for p, f in (("2020/05/a.jpg", "2020/07"), ("2020/06/other.jpg", "2020/07")):
        r = (await rows(engine, "SELECT id, revision FROM asset_files WHERE relative_path = :p", p=p))[0]
        reqs.append(MoveRequest(r["id"], r["revision"], await fid(engine, f)))
    await move_files(engine, settings, reqs, requested_by=user_id, job_id=jid)
    assert len(await ops(engine, batch)) == 2
    seen: list[dict] = []

    async def beat(progress):
        seen.append(progress)

    ub = await new_undo(engine, user_id, batch)
    res = await undo_batch(engine, settings, ub, heartbeat=beat)
    assert codes(res) == [("done", None), ("done", None)]
    originals = {r["id"]: r for r in await ops(engine, batch)}
    assert [r.undoes_id for r in res] == sorted(originals, reverse=True)  # newest first
    assert seen == [{"done": 1, "total": 2, "failed": 0}, {"done": 2, "total": 2, "failed": 0}]
    assert file_state(root) == before


# ---------------------------------------------------------------- refusals


async def test_undo_refuses_when_the_file_changed_since(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    moved = root / "2020" / "06" / "moved.jpg"
    moved.write_bytes(moved.read_bytes() + b"x")  # edited outside the app, not scanned yet
    before = file_state(root)
    ub, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("failed", "source_changed")] and file_state(root) == before
    assert (await ops(engine, ub))[0]["status"] == "failed"


async def test_undo_refuses_when_the_file_was_replaced_and_scanned(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    make_image(root / "2020" / "06" / "moved.jpg", 99)  # another program saved a different photo there
    await scan_library(engine, settings, options=OPT)
    before = file_state(root)
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("failed", "source_changed")] and file_state(root) == before


async def test_undo_refuses_when_the_old_place_is_taken_and_never_overwrites(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    make_image(root / "2020" / "05" / "a.jpg", 77)  # unknown to the library
    before = file_state(root)
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("failed", "destination_exists")] and file_state(root) == before
    await scan_library(engine, settings, options=OPT)  # now the library knows it
    before = file_state(root)
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("failed", "destination_exists")] and file_state(root) == before
    assert await scalar(engine, "SELECT count(*) FROM fs_operations WHERE status = 'pending'") == 0


async def test_undo_with_the_old_folder_gone_never_creates_it_and_can_be_retried(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    before = file_state(root)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    os.rmdir(root / "2020" / "05")  # gone on disk, still in the library
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("failed", "folder_missing")]
    assert not (root / "2020" / "05").exists() and (root / "2020" / "06" / "moved.jpg").exists()
    async with engine.begin() as c:  # gone from the library too
        await c.execute(text("DELETE FROM folders WHERE relative_path = '2020/05'"))
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("failed", "folder_missing")] and not (root / "2020" / "05").exists()
    # The folder comes back (a person made it again): undoing the same batch again now works.
    (root / "2020" / "05").mkdir()
    async with engine.begin() as c:
        await c.execute(
            text("INSERT INTO folders (parent_id, parent_path, name) SELECT id, '2020', '05' FROM folders WHERE relative_path = '2020'")
        )
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("done", None)]
    assert file_state(root) == before


async def test_undo_when_the_file_is_gone_from_disk(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    os.remove(root / "2020" / "06" / "moved.jpg")
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("failed", "source_missing")]
    assert not (root / "2020" / "05" / "a.jpg").exists()


async def test_undo_follows_the_row_not_a_duplicate_copy(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    make_image(root / "2020" / "05" / "copy.jpg", 1)  # same content as a.jpg: one asset, two files
    await scan_library(engine, settings, options=OPT)
    assert await scalar(engine, "SELECT count(*) FROM assets") == 3
    copy_id = await scalar(engine, "SELECT id FROM asset_files WHERE file_name = 'copy.jpg'")
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    # A duplicate lands on the old name: the old place is taken, by a copy of the same photo.
    make_image(root / "2020" / "05" / "a.jpg", 1)
    await scan_library(engine, settings, options=OPT)
    before = file_state(root)
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("failed", "destination_exists")] and file_state(root) == before
    os.remove(root / "2020" / "05" / "a.jpg")
    await scan_library(engine, settings, options=OPT)  # the duplicate is gone again
    _, res = await undo(engine, settings, user_id, b1)
    assert codes(res) == [("done", None)]
    assert await scalar(engine, "SELECT id FROM asset_files WHERE file_name = 'copy.jpg'") == copy_id
    assert await path_of(engine, "copy.jpg") == "2020/05/copy.jpg"


async def test_undo_never_runs_while_the_library_is_read_only(engine, settings, user_id):
    await lib(engine, settings)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    ub = await new_undo(engine, user_id, b1)
    settings.library_writable = False
    with pytest.raises(MoveRefused):
        await undo_batch(engine, settings, ub)
    assert await ops(engine, ub) == [] and (settings.library_root / "2020" / "06" / "moved.jpg").exists()
    settings.library_writable = True
    with pytest.raises(UndoRefused):
        await undo_batch(engine, settings, b1)  # a move batch is not an undo batch
    with pytest.raises(UndoRefused):
        await undo_batch(engine, settings, 987654)


# ---------------------------------------------------------------- folders


async def make_folder(engine, settings, user_id, parent="2020", name="Trip"):
    res = await create_folder(
        engine, settings, parent_id=await fid(engine, parent), name=name, requested_by=user_id
    )
    assert res.status == "done" and res.folder_id is not None, res
    return res


async def test_create_folder_undo_and_redo(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    res = await make_folder(engine, settings, user_id)
    assert (root / "2020" / "Trip").is_dir()
    assert await scalar(engine, "SELECT action FROM fs_batches WHERE id = :b", b=res.batch_id) == "create_folder"

    u1, r1 = await undo(engine, settings, user_id, res.batch_id)
    assert [(r.operation, r.status) for r in r1] == [("create_folder", "done")]
    assert not (root / "2020" / "Trip").exists() and await fid(engine, "2020/Trip") is None
    (op,) = await ops(engine, u1)
    assert (op["operation"], op["status"]) == ("delete_folder", "done")
    assert (root / "2020" / "05").is_dir()  # only that folder went

    u2, r2 = await undo(engine, settings, user_id, u1)  # redo
    assert [(r.operation, r.status) for r in r2] == [("delete_folder", "done")]
    assert (root / "2020" / "Trip").is_dir() and await fid(engine, "2020/Trip") is not None
    assert (await ops(engine, u2))[0]["operation"] == "create_folder"
    assert await scalar(engine, "SELECT count(*) FROM fs_operations WHERE status = 'pending'") == 0


async def test_create_folder_refusals(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    parent = await fid(engine, "2020")
    for bad in ("[Originals]", "[ORIGINALS]", "a/b", "", ".."):
        with pytest.raises(FolderRefused) as e:
            await create_folder(engine, settings, parent_id=parent, name=bad, requested_by=user_id)
        assert e.value.code == "invalid_name"
    with pytest.raises(FolderRefused) as e:
        await create_folder(engine, settings, parent_id=parent, name="05", requested_by=user_id)
    assert e.value.code == "already_exists"
    with pytest.raises(FolderRefused) as e:
        await create_folder(engine, settings, parent_id=parent, name="TRIP", requested_by=user_id)
        await create_folder(engine, settings, parent_id=parent, name="trip", requested_by=user_id)
    assert e.value.code == "already_exists"  # the share ignores case
    with pytest.raises(FolderRefused) as e:
        await create_folder(engine, settings, parent_id=987654, name="x", requested_by=user_id)
    assert e.value.code == "parent_not_found"
    async with engine.begin() as c:
        await c.execute(text("INSERT INTO folders (parent_id, parent_path, name) SELECT id, '2020/05', '[Originals]' FROM folders WHERE relative_path = '2020/05'"))
    hidden = await fid(engine, "2020/05/[Originals]")
    with pytest.raises(FolderRefused) as e:
        await create_folder(engine, settings, parent_id=hidden, name="x", requested_by=user_id)
    assert e.value.code == "parent_not_found"
    settings.library_writable = False
    with pytest.raises(MoveRefused):
        await create_folder(engine, settings, parent_id=parent, name="x", requested_by=user_id)
    assert not (root / "2020" / "x").exists()


@pytest.mark.parametrize("blocker", ["unknown_file", "known_file", "thumb_folder", "missing_row", "child_row", "pending_move"])
async def test_delete_folder_refuses_a_folder_that_is_not_empty(engine, settings, user_id, blocker):
    root = settings.library_root
    await lib(engine, settings)
    res = await make_folder(engine, settings, user_id)
    trip = root / "2020" / "Trip"
    if blocker == "unknown_file":
        make_image(trip / "x.jpg", 40)
    elif blocker == "known_file":
        make_image(trip / "x.jpg", 40)
        await scan_library(engine, settings, options=OPT)
    elif blocker == "thumb_folder":
        (trip / "@__thumb").mkdir()
        (trip / "@__thumb" / "t.jpg").write_bytes(b"thumb")
        (trip / ".@__thumb").mkdir()
    elif blocker == "missing_row":
        make_image(trip / "x.jpg", 40)
        await scan_library(engine, settings, options=OPT)
        os.remove(trip / "x.jpg")
        await scan_library(engine, settings, options=OPT)
        assert await scalar(engine, "SELECT status FROM asset_files WHERE file_name = 'x.jpg'") == "missing"
    elif blocker == "child_row":
        async with engine.begin() as c:
            await c.execute(
                text(
                    "INSERT INTO folders (parent_id, parent_path, name) SELECT id, '2020/Trip', 'Sub' FROM folders WHERE relative_path = '2020/Trip'"
                )
            )
    elif blocker == "pending_move":
        r = (await rows(engine, "SELECT id, asset_id, relative_path FROM asset_files WHERE file_name = 'other.jpg'"))[0]
        async with engine.begin() as c:
            await c.execute(
                text(
                    """INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
                       SELECT 'move_file', :f, :s, '2020/Trip/other.jpg', a.content_hash, :u FROM assets a WHERE a.id = :a"""
                ),
                {"f": r["id"], "s": r["relative_path"], "u": user_id, "a": r["asset_id"]},
            )
    before = file_state(root)
    ub, res_u = await undo(engine, settings, user_id, res.batch_id)
    assert codes(res_u) == [("failed", "folder_not_empty")]
    assert trip.is_dir() and await fid(engine, "2020/Trip") is not None and file_state(root) == before
    if blocker == "thumb_folder":
        assert (trip / "@__thumb" / "t.jpg").read_bytes() == b"thumb" and (trip / ".@__thumb").is_dir()
        # Retry after the blockers are gone: undoing the same batch again works.
        os.remove(trip / "@__thumb" / "t.jpg")
        os.rmdir(trip / "@__thumb")
        os.rmdir(trip / ".@__thumb")
        _, res_u = await undo(engine, settings, user_id, res.batch_id)
        assert codes(res_u) == [("done", None)] and not trip.exists()


async def test_delete_folder_removes_nothing_but_an_empty_folder(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    res = await make_folder(engine, settings, user_id)
    await make_folder(engine, settings, user_id, parent="2020/Trip", name="Inner")
    before = file_state(root)
    _, res_u = await undo(engine, settings, user_id, res.batch_id)
    assert codes(res_u) == [("failed", "folder_not_empty")]  # it has a subfolder
    assert (root / "2020" / "Trip" / "Inner").is_dir() and file_state(root) == before


# ---------------------------------------------------------------- crashes


CRASH_STEPS = [
    "after_pending_commit",
    "before_rename",
    "after_rename",
    "after_sidecar",
    "after_fsync",
    "before_db_commit",
    "after_db_commit",
]


async def _resume(how, engine, settings, ub):
    if how == "startup":
        counts = await recover_pending(engine, settings)
        assert counts["pending"] == 0
    else:  # the job runs again
        await undo_batch(engine, settings, ub)


@pytest.mark.parametrize("how", ["startup", "rerun"])
@pytest.mark.parametrize("link_fallback", [False, True])
@pytest.mark.parametrize("step", CRASH_STEPS + ["after_link"])
async def test_crash_at_every_step_of_an_undone_move(engine, settings, user_id, step, link_fallback, how):
    if step == "after_link" and not link_fallback:
        pytest.skip("only the link fallback has this step")
    root = settings.library_root
    await lib(engine, settings)
    before = file_state(root)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "b.jpg")
    ub = await new_undo(engine, user_id, b1)
    fsops.FORCE_LINK_FALLBACK = link_fallback

    def hook(name):
        if name == step:
            raise Crash

    moves.STEP_HOOK = hook
    with pytest.raises(Crash):
        await undo_batch(engine, settings, ub)
    moves.STEP_HOOK = None
    # Whatever the crash left, nothing was lost and nothing was overwritten.
    data = (root / "2020" / "06" / "b.jpg").read_bytes() if (root / "2020" / "06" / "b.jpg").exists() else (root / "2020" / "05" / "a.jpg").read_bytes()
    assert len([p for p in (root / "2020").rglob("*.jpg") if p.read_bytes() == data]) in (1, 2)

    await _resume(how, engine, settings, ub)
    assert file_state(root) == before
    assert await path_of(engine, "a.jpg") == "2020/05/a.jpg"
    (op,) = await ops(engine, ub)
    assert (op["status"], op["error_code"]) == ("done", None)
    await _resume(how, engine, settings, ub)  # twice changes nothing
    assert len(await ops(engine, ub)) == 1
    await quiet_scan(engine, settings)


FOLDER_REMOVE_STEPS = ["after_pending_commit", "before_rmdir", "after_rmdir", "before_db_commit", "after_db_commit"]


@pytest.mark.parametrize("how", ["startup", "rerun"])
@pytest.mark.parametrize("step", FOLDER_REMOVE_STEPS)
async def test_crash_at_every_step_of_removing_a_folder(engine, settings, user_id, step, how):
    root = settings.library_root
    await lib(engine, settings)
    res = await make_folder(engine, settings, user_id)
    ub = await new_undo(engine, user_id, res.batch_id)

    def hook(name):
        if name == step:
            raise Crash

    moves.STEP_HOOK = hook
    with pytest.raises(Crash):
        await undo_batch(engine, settings, ub)
    moves.STEP_HOOK = None
    await _resume(how, engine, settings, ub)
    assert not (root / "2020" / "Trip").exists() and await fid(engine, "2020/Trip") is None
    (op,) = await ops(engine, ub)
    assert (op["operation"], op["status"]) == ("delete_folder", "done")
    assert (root / "2020" / "05").is_dir()
    await _resume(how, engine, settings, ub)
    assert len(await ops(engine, ub)) == 1


FOLDER_CREATE_STEPS = ["after_pending_commit", "before_mkdir", "after_mkdir", "before_db_commit", "after_db_commit"]


@pytest.mark.parametrize("how", ["startup", "rerun"])
@pytest.mark.parametrize("step", FOLDER_CREATE_STEPS)
async def test_crash_at_every_step_of_creating_a_folder_again(engine, settings, user_id, step, how):
    root = settings.library_root
    await lib(engine, settings)
    res = await make_folder(engine, settings, user_id)
    u1, _ = await undo(engine, settings, user_id, res.batch_id)
    u2 = await new_undo(engine, user_id, u1)  # redo

    def hook(name):
        if name == step:
            raise Crash

    moves.STEP_HOOK = hook
    with pytest.raises(Crash):
        await undo_batch(engine, settings, u2)
    moves.STEP_HOOK = None
    await _resume(how, engine, settings, u2)
    assert (root / "2020" / "Trip").is_dir() and await fid(engine, "2020/Trip") is not None
    (op,) = await ops(engine, u2)
    assert (op["operation"], op["status"]) == ("create_folder", "done")
    await _resume(how, engine, settings, u2)
    assert len(await ops(engine, u2)) == 1
    assert await scalar(engine, "SELECT count(*) FROM folders WHERE relative_path = '2020/Trip'") == 1


@pytest.mark.parametrize("how", ["startup", "rerun"])
async def test_recovery_of_a_pending_removal_that_is_no_longer_empty_touches_nothing(engine, settings, user_id, how):
    root = settings.library_root
    await lib(engine, settings)
    res = await make_folder(engine, settings, user_id)
    ub = await new_undo(engine, user_id, res.batch_id)

    def hook(name):
        if name == "after_pending_commit":
            raise Crash

    moves.STEP_HOOK = hook
    with pytest.raises(Crash):
        await undo_batch(engine, settings, ub)
    moves.STEP_HOOK = None
    (root / "2020" / "Trip" / "notes.txt").write_text("keep me")  # somebody used the folder meanwhile
    await _resume(how, engine, settings, ub) if how == "rerun" else await recover_pending(engine, settings)
    assert (await ops(engine, ub))[0]["error_code"] == "folder_not_empty"
    assert (root / "2020" / "Trip" / "notes.txt").read_text() == "keep me"
    assert await fid(engine, "2020/Trip") is not None


async def test_recovery_leaves_a_pending_removal_alone_while_the_library_is_read_only(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    res = await make_folder(engine, settings, user_id)
    ub = await new_undo(engine, user_id, res.batch_id)

    def hook(name):
        if name == "after_pending_commit":
            raise Crash

    moves.STEP_HOOK = hook
    with pytest.raises(Crash):
        await undo_batch(engine, settings, ub)
    moves.STEP_HOOK = None
    settings.library_writable = False
    assert (await recover_pending(engine, settings))["pending"] == 1
    assert (root / "2020" / "Trip").is_dir()
    settings.library_writable = True
    assert (await recover_pending(engine, settings))["done"] == 1 and not (root / "2020" / "Trip").exists()


# ---------------------------------------------------------------- repeats and races


async def test_running_the_same_undo_twice_changes_nothing_the_second_time(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    ub, first = await undo(engine, settings, user_id, b1)
    state = file_state(root)
    assert codes(first) == [("done", None)]
    assert await undo_batch(engine, settings, ub) == []
    # A second undo batch of the same batch has nothing to reverse either.
    ub2 = await new_undo(engine, user_id, b1)
    assert await undo_batch(engine, settings, ub2) == []
    assert file_state(root) == state and len(await ops(engine, ub)) == 1 and await ops(engine, ub2) == []


async def test_two_undo_batches_of_one_batch_run_together_reverse_it_once(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    before = file_state(root)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    ub1, ub2 = await new_undo(engine, user_id, b1), await new_undo(engine, user_id, b1)
    r1, r2 = await asyncio.gather(undo_batch(engine, settings, ub1), undo_batch(engine, settings, ub2))
    statuses = sorted(r.status for r in r1 + r2)
    assert statuses in (["done"], ["done", "skipped"])
    original = (await ops(engine, b1))[0]["id"]
    assert await scalar(
        engine, "SELECT count(*) FROM fs_operations WHERE undoes_id = :o AND status <> 'failed'", o=original
    ) == 1
    assert file_state(root) == before and await scalar(engine, "SELECT count(*) FROM fs_operations WHERE status = 'pending'") == 0


async def test_undo_and_a_move_to_the_old_place_do_not_overwrite_each_other(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")
    hashes = {blake3.blake3(p.read_bytes()).hexdigest() for p in root.rglob("*.jpg")}
    ub = await new_undo(engine, user_id, b1)
    r = (await rows(engine, "SELECT id, revision FROM asset_files WHERE relative_path = '2020/06/other.jpg'"))[0]
    rival = MoveRequest(r["id"], r["revision"], await fid(engine, "2020/05"), "a.jpg")
    undone, moved = await asyncio.gather(
        undo_batch(engine, settings, ub), move_files(engine, settings, [rival], requested_by=user_id)
    )
    outcomes = sorted([undone[0].status, moved[0].status])
    assert outcomes == ["done", "failed"]  # one of them got the name
    assert {blake3.blake3(p.read_bytes()).hexdigest() for p in root.rglob("*.jpg")} == hashes
    assert len(list(root.rglob("*.jpg"))) == 3
    assert await scalar(engine, "SELECT count(*) FROM fs_operations WHERE status = 'pending'") == 0
    await scan_library(engine, settings, options=OPT)


async def test_removing_a_folder_and_moving_into_it_at_once_never_loses_the_photo(engine, settings, user_id):
    root = settings.library_root
    await lib(engine, settings)
    res = await make_folder(engine, settings, user_id)
    other = (await rows(engine, "SELECT id, revision FROM asset_files WHERE file_name = 'other.jpg'"))[0]
    ub = await new_undo(engine, user_id, res.batch_id)
    into = MoveRequest(other["id"], other["revision"], res.folder_id)
    removed, moved = await asyncio.gather(
        undo_batch(engine, settings, ub), move_files(engine, settings, [into], requested_by=user_id)
    )
    trip = root / "2020" / "Trip"
    found = [p for p in root.rglob("other.jpg")]
    assert len(found) == 1  # never lost, never twice
    if moved[0].status == "done":
        assert found[0].parent == trip and removed[0].error_code == "folder_not_empty" and await fid(engine, "2020/Trip") is not None
    else:
        assert found[0].parent == root / "2020" / "06" and not trip.exists() and removed[0].status == "done"
    assert await scalar(engine, "SELECT count(*) FROM fs_operations WHERE status = 'pending'") == 0
    assert await scalar(engine, "SELECT relative_path FROM asset_files WHERE file_name = 'other.jpg'") == found[0].relative_to(root).as_posix()


# ---------------------------------------------------------------- the job


async def test_undo_file_batch_job_end_to_end(engine, settings, user_id):
    from backend.core.config import Settings
    from backend.core.jobs import JobContext, JobError, claim_jobs
    from backend.sync.handlers import HANDLERS

    root = settings.library_root
    await lib(engine, settings)
    before = file_state(root)
    b1 = await move(engine, settings, user_id, "2020/05/a.jpg", "2020/06", "moved.jpg")

    async def run(target, writable=True):
        ub = await new_undo(engine, user_id, target)
        async with engine.begin() as c:
            jid = (
                await c.execute(
                    text("SELECT enqueue_job('undo_file_batch', :k, NULL, CAST(:p AS jsonb), NULL, :u)"),
                    {"k": f"batch:{target}", "p": f'{{"batch_id": {ub}}}', "u": user_id},
                )
            ).scalar_one()
            await c.execute(text("UPDATE fs_batches SET job_id = :j WHERE id = :b"), {"j": jid, "b": ub})
        (row,) = await claim_jobs(engine, ["undo_file_batch"], 1)
        cs = Settings(
            database_url=settings.database_url,
            library_root=root,
            data_dir=settings.data_dir,
            library_writable=writable,
        )
        ctx = JobContext(row["id"], row["job_type"], None, row["payload"], cs, engine, row["lease_token"])
        await HANDLERS["undo_file_batch"](ctx)
        assert ctx.finished
        return ub, jid

    ub, jid = await run(b1)
    assert file_state(root) == before
    assert await scalar(engine, "SELECT progress FROM jobs WHERE id = :j", j=jid) == {"done": 1, "total": 1, "failed": 0}
    assert await scalar(engine, "SELECT job_id FROM fs_operations WHERE batch_id = :b", b=ub) == jid
    # Redo through the job, and a read-only library is refused without retry.
    with pytest.raises(JobError) as e:
        await run(ub, writable=False)
    assert e.value.code == "library_read_only" and not e.value.retry
    assert file_state(root) == before
    # A job without a batch is a bad job.
    async with engine.begin() as c:
        await c.execute(text("SELECT enqueue_job('undo_file_batch', 'batch:none', NULL, '{}', NULL, :u)"), {"u": user_id})
    (row,) = await claim_jobs(engine, ["undo_file_batch"], 1)
    from backend.core.jobs import JobContext as JC

    cs = Settings(database_url=settings.database_url, library_root=root, data_dir=settings.data_dir, library_writable=True)
    with pytest.raises(JobError) as e:
        await HANDLERS["undo_file_batch"](JC(row["id"], row["job_type"], None, row["payload"], cs, engine, row["lease_token"]))
    assert e.value.code == "bad_job" and not e.value.retry
