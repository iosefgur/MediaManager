"""Moves and renames: the procedure, every crash point, and the refusals."""

from __future__ import annotations

import asyncio
import os
import shutil
import unicodedata

import blake3
import pytest
from sqlalchemy import text

from backend.sync import fsops, moves
from backend.sync.moves import MoveRefused, MoveRequest, move_files, recover_pending
from backend.sync.scanner import ScanOptions, scan_library

from .conftest import file_state, make_image, rows, scalar

pytestmark = pytest.mark.asyncio


class Crash(BaseException):
    """A process that dies: not caught by any `except Exception`."""


@pytest.fixture(autouse=True)
def _reset_hooks():
    moves.STEP_HOOK = None
    fsops.FORCE_LINK_FALLBACK = False
    yield
    moves.STEP_HOOK = None
    fsops.FORCE_LINK_FALLBACK = False


async def library(engine, settings):
    root = settings.library_root
    a = make_image(root / "2020" / "05" / "a.jpg", 1)
    make_image(root / "2020" / "06" / "other.jpg", 2)  # makes the destination folder known
    (root / "2020" / "05" / "a.jpg.xmp").write_text("<x/>")
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    return a


async def file_row(engine, name):
    return (await rows(engine, "SELECT * FROM asset_files WHERE file_name = :n", n=name))[0]


async def folder_id(engine, path):
    return await scalar(engine, "SELECT id FROM folders WHERE relative_path = :p", p=path)


async def req(engine, name, folder, new_name=None):
    r = await file_row(engine, name)
    return MoveRequest(r["id"], r["revision"], await folder_id(engine, folder), new_name)


async def op_rows(engine):
    return await rows(
        engine, "SELECT id, status, error_code, source_path, dest_path FROM fs_operations ORDER BY id"
    )


async def test_move_and_rename_with_sidecar(engine, settings, user_id):
    root = settings.library_root
    a = await library(engine, settings)
    data = a.read_bytes()
    mtime = a.stat().st_mtime_ns
    r = await move_files(
        engine, settings, [await req(engine, "a.jpg", "2020/06", "moved.jpg")], requested_by=user_id
    )
    assert [(x.status, x.error_code) for x in r] == [("done", None)]
    dest = root / "2020" / "06" / "moved.jpg"
    assert dest.read_bytes() == data and dest.stat().st_mtime_ns == mtime and not a.exists()
    assert (root / "2020" / "06" / "moved.jpg.xmp").exists() and not (
        root / "2020" / "05" / "a.jpg.xmp"
    ).exists()
    row = await file_row(engine, "moved.jpg")
    assert (row["relative_path"], row["revision"]) == ("2020/06/moved.jpg", 2)
    assert await scalar(engine, "SELECT count(*) FROM assets") == 2
    (op,) = await op_rows(engine)
    assert op["status"] == "done"
    assert (
        await scalar(
            engine, "SELECT count(*) FROM suppression_tokens WHERE expires_at < now() + interval '1 minute'"
        )
        == 2
    )
    # The next scan sees nothing to do.
    s = await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    assert (s.files_moved, s.files_added, s.files_missing, s.files_changed) == (0, 0, 0, 0)


async def test_refused_while_library_is_read_only(engine, settings, user_id):
    a = await library(engine, settings)
    settings.library_writable = False
    r = await req(engine, "a.jpg", "2020/06")
    with pytest.raises(MoveRefused):
        await move_files(engine, settings, [r], requested_by=user_id)
    assert a.exists() and await op_rows(engine) == []
    assert (await recover_pending(engine, settings)) == {"done": 0, "failed": 0, "pending": 0}


async def test_destination_exists_is_never_overwritten(engine, settings, user_id):
    root = settings.library_root
    a = await library(engine, settings)
    make_image(root / "2020" / "06" / "a.jpg", 77)  # unknown to the database
    before = file_state(root)
    r = await move_files(engine, settings, [await req(engine, "a.jpg", "2020/06")], requested_by=user_id)
    assert (r[0].status, r[0].error_code) == ("failed", "destination_exists")
    assert file_state(root) == before and a.exists()
    # A destination the database knows.
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    r = await move_files(engine, settings, [await req(engine, "a.jpg", "2020/06")], requested_by=user_id)
    assert r[0].error_code == "destination_exists" and file_state(root) == before
    assert {o["status"] for o in await op_rows(engine)} == {"failed"}


async def test_stale_revision_and_missing_file(engine, settings, user_id):
    root = settings.library_root
    a = await library(engine, settings)
    rq = await req(engine, "a.jpg", "2020/06")
    rq.revision -= 1
    r = await move_files(engine, settings, [rq], requested_by=user_id)
    assert r[0].error_code == "source_changed" and a.exists()
    # Changed on disk after the scan.
    rq = await req(engine, "a.jpg", "2020/06")
    a.write_bytes(a.read_bytes() + b"x")
    r = await move_files(engine, settings, [rq], requested_by=user_id)
    assert r[0].error_code == "source_changed" and a.exists()
    # Gone from disk.
    os.remove(a)
    r = await move_files(engine, settings, [await req(engine, "a.jpg", "2020/06")], requested_by=user_id)
    assert r[0].error_code == "source_changed" or r[0].error_code == "source_missing"
    assert not (root / "2020" / "06" / "a.jpg").exists()


async def test_extension_cannot_change(engine, settings, user_id):
    a = await library(engine, settings)
    r = await move_files(
        engine, settings, [await req(engine, "a.jpg", "2020/05", "a.png")], requested_by=user_id
    )
    assert r[0].status == "failed" and a.exists()


async def test_missing_row_at_destination_is_replaced(engine, settings, user_id):
    root = settings.library_root
    await library(engine, settings)
    make_image(root / "2020" / "06" / "a.jpg", 5)
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    os.remove(root / "2020" / "06" / "a.jpg")
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    assert (
        await scalar(engine, "SELECT status FROM asset_files WHERE relative_path = '2020/06/a.jpg'")
        == "missing"
    )
    r = await move_files(
        engine, settings, [await _req_by_path(engine, "2020/05/a.jpg", "2020/06")], requested_by=user_id
    )
    assert r[0].status == "done"
    assert (
        await scalar(
            engine,
            "SELECT count(*) FROM asset_files WHERE relative_path = '2020/06/a.jpg' AND status = 'present'",
        )
        == 1
    )
    assert await scalar(engine, "SELECT count(*) FROM asset_files") == 2


async def _req_by_path(engine, path, folder, new_name=None):
    r = (await rows(engine, "SELECT * FROM asset_files WHERE relative_path = :p", p=path))[0]
    return MoveRequest(r["id"], r["revision"], await folder_id(engine, folder), new_name)


async def test_case_only_and_unicode_form_renames(engine, settings, user_id):
    root = settings.library_root
    make_image(root / "2020" / "photo.jpg", 1)
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    r = await move_files(
        engine,
        settings,
        [await _req_by_path(engine, "2020/photo.jpg", "2020", "PHOTO.JPG")],
        requested_by=user_id,
    )
    assert r[0].status == "done"
    assert "PHOTO.JPG" in os.listdir(root / "2020")
    assert (await file_row(engine, "PHOTO.JPG"))["relative_path"] == "2020/PHOTO.JPG"
    name = "caf\u00e9.jpg"
    nfd = unicodedata.normalize("NFD", name)
    make_image(root / "2020" / name, 2)
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    r = await move_files(
        engine, settings, [await _req_by_path(engine, "2020/" + name, "2020", nfd)], requested_by=user_id
    )
    assert (
        r[0].status == "done" and nfd in os.listdir(root / "2020") and name not in os.listdir(root / "2020")
    )


async def test_concurrent_moves_to_one_destination(engine, settings, user_id):
    root = settings.library_root
    await library(engine, settings)
    make_image(root / "2020" / "05" / "b.jpg", 3)
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    ra = await _req_by_path(engine, "2020/05/a.jpg", "2020/06", "same.jpg")
    rb = await _req_by_path(engine, "2020/05/b.jpg", "2020/06", "same.jpg")
    results = await asyncio.gather(
        move_files(engine, settings, [ra], requested_by=user_id),
        move_files(engine, settings, [rb], requested_by=user_id),
    )
    codes = sorted((r[0].status, r[0].error_code or "") for r in results)
    assert codes == [("done", ""), ("failed", "destination_exists")]
    survivors = [p for p in (root / "2020" / "05").iterdir() if p.suffix == ".jpg"]
    assert len(survivors) == 1 and (root / "2020" / "06" / "same.jpg").exists()
    assert await scalar(engine, "SELECT count(*) FROM fs_operations WHERE status = 'pending'") == 0


async def test_suppression_tokens_follow_the_operation(engine, settings, user_id):
    await library(engine, settings)

    def hook(step):
        if step == "after_pending_commit":
            raise Crash

    moves.STEP_HOOK = hook
    with pytest.raises(Crash):
        await move_files(engine, settings, [await req(engine, "a.jpg", "2020/06")], requested_by=user_id)
    toks = await rows(
        engine, "SELECT path_key, expires_at - now() AS left FROM suppression_tokens ORDER BY path_key"
    )
    assert [t["path_key"] for t in toks] == ["2020/05/a.jpg", "2020/06/a.jpg"]
    assert all(t["left"].total_seconds() > 500 for t in toks)
    moves.STEP_HOOK = None
    await recover_pending(engine, settings)
    left = await scalar(engine, "SELECT max(expires_at) - now() FROM suppression_tokens")
    assert left.total_seconds() <= 31


CRASH_STEPS = [
    "after_pending_commit",
    "before_rename",
    "after_rename",
    "after_sidecar",
    "after_fsync",
    "before_db_commit",
    "after_db_commit",
]


@pytest.mark.parametrize("link_fallback", [False, True])
@pytest.mark.parametrize("step", CRASH_STEPS + ["after_link"])
async def test_crash_at_every_step_recovers(engine, settings, user_id, step, link_fallback):
    root = settings.library_root
    a = await library(engine, settings)
    if step == "after_link" and not link_fallback:
        pytest.skip("only the link fallback has this step")
    fsops.FORCE_LINK_FALLBACK = link_fallback
    data = a.read_bytes()
    digest = blake3.blake3(data).digest()
    state_before = file_state(root)

    def hook(name):
        if name == step:
            raise Crash

    moves.STEP_HOOK = hook
    with pytest.raises(Crash):
        await move_files(
            engine, settings, [await req(engine, "a.jpg", "2020/06", "b.jpg")], requested_by=user_id
        )
    moves.STEP_HOOK = None

    # Whatever the crash left, nothing was lost and nothing was overwritten.
    present = [p for p in (root / "2020").rglob("*.jpg") if p.read_bytes() == data]
    assert len(present) in (1, 2)

    counts = await recover_pending(engine, settings)
    assert counts["pending"] == 0
    dest = root / "2020" / "06" / "b.jpg"
    assert dest.read_bytes() == data and not a.exists()
    assert (root / "2020" / "06" / "b.jpg.xmp").exists() and not (root / "2020" / "05" / "a.jpg.xmp").exists()
    row = await file_row(engine, "b.jpg")
    assert (
        row["relative_path"] == "2020/06/b.jpg"
        and bytes(await scalar(engine, "SELECT content_hash FROM assets WHERE id = :i", i=row["asset_id"]))
        == digest
    )
    assert await scalar(engine, "SELECT count(*) FROM asset_files") == 2
    (op,) = await op_rows(engine)
    assert (op["status"], op["error_code"]) == ("done", None)
    # Recovery twice changes nothing, and the next scan agrees with the database.
    again = await recover_pending(engine, settings)
    assert again == {"done": 0, "failed": 0, "pending": 0}
    s = await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    assert (s.files_moved, s.files_added, s.files_missing, s.files_changed) == (0, 0, 0, 0)
    other = file_state(root)
    assert other["2020/06/other.jpg"] == state_before["2020/06/other.jpg"]


async def test_scan_between_crash_and_recovery_does_not_interfere(engine, settings, user_id):
    root = settings.library_root
    await library(engine, settings)

    def hook(name):
        if name == "after_rename":
            raise Crash

    moves.STEP_HOOK = hook
    with pytest.raises(Crash):
        await move_files(engine, settings, [await req(engine, "a.jpg", "2020/06")], requested_by=user_id)
    moves.STEP_HOOK = None
    s = await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    assert (s.files_moved, s.files_added, s.files_missing) == (0, 0, 0)
    assert (await file_row(engine, "a.jpg"))["relative_path"] == "2020/05/a.jpg"
    await recover_pending(engine, settings)
    assert (await file_row(engine, "a.jpg"))["relative_path"] == "2020/06/a.jpg"
    assert (root / "2020" / "06" / "a.jpg").exists()


async def _pending_op(engine, user_id, file_name="a.jpg", dest="2020/06/a.jpg"):
    r = await file_row(engine, file_name)
    async with engine.begin() as c:
        return (
            await c.execute(
                text(
                    """INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
               SELECT 'move_file', :f, :s, :d, a.content_hash, :u FROM assets a WHERE a.id = :a RETURNING id"""
                ),
                {"f": r["id"], "s": r["relative_path"], "d": dest, "u": user_id, "a": r["asset_id"]},
            )
        ).scalar_one()


async def test_recovery_source_present_destination_is_another_file(engine, settings, user_id):
    root = settings.library_root
    a = await library(engine, settings)
    make_image(root / "2020" / "06" / "a.jpg", 99)
    before = file_state(root)
    await _pending_op(engine, user_id)
    await recover_pending(engine, settings)
    assert file_state(root) == before and a.exists()
    assert (await op_rows(engine))[0]["error_code"] == "destination_exists"


async def test_recovery_both_absent_and_destination_other_hash(engine, settings, user_id):
    root = settings.library_root
    a = await library(engine, settings)
    await _pending_op(engine, user_id)
    os.remove(a)
    await recover_pending(engine, settings)
    assert (await op_rows(engine))[0]["error_code"] == "source_missing"
    # Absent source and a destination with a different hash: touch nothing.
    await _pending_op(engine, user_id, file_name="other.jpg", dest="2020/05/x.jpg")
    make_image(root / "2020" / "05" / "x.jpg", 123)
    other = root / "2020" / "06" / "other.jpg"
    os.remove(other)
    before = file_state(root)
    await recover_pending(engine, settings)
    assert (await op_rows(engine))[1]["error_code"] == "source_missing"
    assert file_state(root) == before


async def test_recovery_leaves_operations_alone_when_the_library_is_unreachable(
    engine, settings, user_id, tmp_path
):
    await library(engine, settings)
    await _pending_op(engine, user_id)
    real = settings.library_root
    hidden = tmp_path / "hidden"
    real.rename(hidden)  # the share is gone
    assert (await recover_pending(engine, settings))["pending"] == 1
    real.mkdir()  # the share is there but looks empty
    assert (await recover_pending(engine, settings))["pending"] == 1
    real.rmdir()
    hidden.rename(real)
    settings.library_writable = False
    assert (await recover_pending(engine, settings))["pending"] == 1
    assert (await op_rows(engine))[0]["status"] == "pending"
    settings.library_writable = True
    assert (await recover_pending(engine, settings))["done"] == 1


async def test_job_that_runs_again_does_not_repeat_moves(engine, settings, user_id):
    await library(engine, settings)
    async with engine.begin() as c:
        jid = (
            await c.execute(
                text("SELECT enqueue_job('move_files', 'request:x', NULL, '{}', NULL, :u)"), {"u": user_id}
            )
        ).scalar_one()
    rq = await req(engine, "a.jpg", "2020/06")
    r1 = await move_files(engine, settings, [rq], requested_by=user_id, job_id=jid)
    r2 = await move_files(engine, settings, [rq], requested_by=user_id, job_id=jid)
    assert r1[0].status == r2[0].status == "done" and r1[0].operation_id == r2[0].operation_id
    assert len(await op_rows(engine)) == 1


async def test_moves_never_modify_content(engine, settings, user_id):
    root = settings.library_root
    await library(engine, settings)
    h = {k.rsplit("/", 1)[-1]: v for k, v in file_state(root).items()}
    await move_files(engine, settings, [await req(engine, "a.jpg", "2020/06", "n.jpg")], requested_by=user_id)
    after = {k.rsplit("/", 1)[-1]: v for k, v in file_state(root).items()}
    assert after["n.jpg"] == h["a.jpg"] and after["other.jpg"] == h["other.jpg"]
    shutil.rmtree(root)


async def _create_op(engine, user_id, dest, digest, detail):
    async with engine.begin() as c:
        return (
            await c.execute(
                text(
                    """INSERT INTO fs_operations (operation, dest_path, content_hash, requested_by, detail)
               VALUES ('create_file', :d, :h, :u, CAST(:j AS jsonb)) RETURNING id"""
                ),
                {"d": dest, "h": digest, "u": user_id, "j": detail},
            )
        ).scalar_one()


async def test_recovery_of_a_created_derived_file(engine, settings, user_id):
    import json

    root = settings.library_root
    await library(engine, settings)
    src_asset = await scalar(engine, "SELECT asset_id FROM asset_files WHERE file_name = 'a.jpg'")
    made = make_image(root / "2020" / "05" / "a_topaz.jpg", 50)
    digest = blake3.blake3(made.read_bytes()).digest()
    detail = json.dumps({"derived_from_id": src_asset, "derivation_kind": "external_edit"})
    op = await _create_op(engine, user_id, "2020/05/a_topaz.jpg", digest, detail)
    tmp = root / "2020" / "05" / f".mm-{op}.tmp"
    tmp.write_bytes(b"partial")
    await recover_pending(engine, settings)
    assert not tmp.exists() and made.exists()
    row = (
        await rows(
            engine,
            "SELECT a.derived_from_id, a.derivation_kind FROM assets a JOIN asset_files f ON f.asset_id = a.id WHERE f.file_name = 'a_topaz.jpg'",
        )
    )[0]
    assert (row["derived_from_id"], row["derivation_kind"]) == (src_asset, "external_edit")
    assert (await op_rows(engine))[0]["status"] == "done"
    # The file never appeared: clean up and fail, nothing registered.
    op2 = await _create_op(engine, user_id, "2020/05/never.jpg", digest, "{}")
    (root / "2020" / "05" / f".mm-{op2}.tmp").write_bytes(b"x")
    await recover_pending(engine, settings)
    assert not (root / "2020" / "05" / f".mm-{op2}.tmp").exists()
    assert (await op_rows(engine))[1]["status"] == "failed"
    # A different file at the destination is never taken over.
    make_image(root / "2020" / "05" / "taken.jpg", 60)
    await _create_op(engine, user_id, "2020/05/taken.jpg", digest, "{}")
    await recover_pending(engine, settings)
    assert (await op_rows(engine))[2]["error_code"] == "destination_exists"


async def test_progress_shape_and_job_ends_done_when_some_fail(engine, settings, user_id):
    root = settings.library_root
    await library(engine, settings)
    make_image(root / "2020" / "06" / "a.jpg", 9)  # makes the first move fail
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    seen: list[dict] = []

    async def beat(progress):
        seen.append(progress)

    good = await _req_by_path(engine, "2020/06/other.jpg", "2020/05")
    bad = await _req_by_path(engine, "2020/05/a.jpg", "2020/06")
    results = await move_files(engine, settings, [bad, good], requested_by=user_id, heartbeat=beat)
    assert [r.status for r in results] == ["failed", "done"]
    assert seen == [{"done": 1, "total": 2, "failed": 1}, {"done": 2, "total": 2, "failed": 1}]
