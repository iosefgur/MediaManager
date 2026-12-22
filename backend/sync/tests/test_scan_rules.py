"""Reconcile rules of the scanner, one scenario each. Libraries are synthetic and temporary."""

from __future__ import annotations

import os
import shutil
import unicodedata

import pytest
from sqlalchemy import text

from backend.sync import scanner as scanner_mod
from backend.sync.scanner import ScanOptions, scan_library

from .conftest import file_state, make_image, rows, scalar

pytestmark = pytest.mark.asyncio
OPT = ScanOptions(quiet_seconds=0)


async def scan(engine, settings, **kw):
    kw.setdefault("options", OPT)
    return await scan_library(engine, settings, **kw)


async def files(engine):
    return await rows(
        engine,
        "SELECT id, asset_id, relative_path, file_name, status FROM asset_files ORDER BY relative_path",
    )


async def test_move_to_another_folder_keeps_the_asset(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "05" / "a.jpg", 1)
    await scan(engine, settings)
    before = (await files(engine))[0]
    (root / "2020" / "06").mkdir()
    shutil.move(root / "2020" / "05" / "a.jpg", root / "2020" / "06" / "a.jpg")
    s = await scan(engine, settings)
    after = await files(engine)
    assert (s.files_moved, s.files_added, s.files_missing) == (1, 0, 0)
    assert len(after) == 1 and after[0]["id"] == before["id"] and after[0]["asset_id"] == before["asset_id"]
    assert after[0]["relative_path"] == "2020/06/a.jpg"
    assert await scalar(engine, "SELECT count(*) FROM assets") == 1


async def test_move_processed_before_or_after_its_source_directory(engine, settings):
    """The destination sorts before the source here, so the new path is seen first."""
    root = settings.library_root
    make_image(root / "2020" / "b" / "a.jpg", 1)
    await scan(engine, settings)
    (root / "2020" / "a").mkdir()
    shutil.move(root / "2020" / "b" / "a.jpg", root / "2020" / "a" / "a.jpg")
    s = await scan(engine, settings)
    assert (s.files_moved, s.files_added, s.files_missing) == (1, 0, 0)


async def test_rename_in_same_folder(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    await scan(engine, settings)
    os.rename(root / "2020" / "a.jpg", root / "2020" / "renamed.jpg")
    s = await scan(engine, settings)
    assert (s.files_moved, s.files_added) == (1, 0)
    assert (await files(engine))[0]["file_name"] == "renamed.jpg"
    # Same folder: nothing needs reading again.
    assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = 'extract_metadata'") == 1


async def test_case_only_rename(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "img_1.jpg", 1)
    await scan(engine, settings)
    os.rename(root / "2020" / "img_1.jpg", root / "2020" / "IMG_1.JPG")
    s = await scan(engine, settings)
    assert (s.files_moved, s.files_added, s.files_missing, s.files_changed) == (0, 0, 0, 0)
    assert [f["file_name"] for f in await files(engine)] == ["IMG_1.JPG"]
    assert await scalar(engine, "SELECT count(*) FROM assets") == 1


async def test_hebrew_names_nfc_and_nfd_are_one_path(engine, settings):
    root = settings.library_root
    name = "\u05e9\u05dc\u05d5\u05dd caf\u00e9.jpg"
    nfc, nfd = unicodedata.normalize("NFC", name), unicodedata.normalize("NFD", name)
    assert nfc != nfd
    make_image(root / "2020" / nfc, 1)
    await scan(engine, settings)
    os.rename(root / "2020" / nfc, root / "2020" / nfd)  # another program re-saved the name
    s = await scan(engine, settings)
    assert (s.files_moved, s.files_added, s.files_missing) == (0, 0, 0)
    fl = await files(engine)
    assert len(fl) == 1 and fl[0]["file_name"] == nfd  # stored name follows the disk


async def test_path_collision_keeps_first(engine, settings):
    root = settings.library_root
    nfc, nfd = "caf\u00e9.jpg", unicodedata.normalize("NFD", "caf\u00e9.jpg")
    make_image(root / "2020" / nfc, 1)
    make_image(root / "2020" / nfd, 2)
    if len(list((root / "2020").iterdir())) < 2:
        pytest.skip("filesystem folds the two names")
    s = await scan(engine, settings)
    assert (s.files_added, s.files_failed) == (1, 1)
    assert await scalar(engine, "SELECT code FROM scan_issues") == "path_collision"
    s2 = await scan(engine, settings)
    assert (s2.files_added, s2.files_changed, s2.files_moved) == (0, 0, 0)


async def test_copy_is_a_duplicate_not_a_move(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    await scan(engine, settings)
    shutil.copy2(root / "2020" / "a.jpg", root / "2020" / "copy.jpg")
    s = await scan(engine, settings)
    assert (s.files_added, s.files_moved) == (1, 0) and s.extra["duplicates"] == 1
    assert await scalar(engine, "SELECT count(*) FROM assets") == 1
    assert await scalar(engine, "SELECT count(*) FROM asset_files") == 2
    # The original goes away: it becomes missing, the copy stays present.
    os.remove(root / "2020" / "a.jpg")
    s = await scan(engine, settings)
    assert s.files_missing == 1
    st = {f["file_name"]: f["status"] for f in await files(engine)}
    assert st == {"a.jpg": "missing", "copy.jpg": "present"}
    assert await scalar(engine, "SELECT count(*) FROM assets") == 1


async def test_missing_then_back_and_never_deleted(engine, settings):
    root = settings.library_root
    p = make_image(root / "2020" / "a.jpg", 1)
    make_image(root / "2020" / "b.jpg", 2)
    await scan(engine, settings)
    keep = p.read_bytes()
    os.remove(p)
    s = await scan(engine, settings)
    assert s.files_missing == 1 and await scalar(engine, "SELECT count(*) FROM assets") == 2
    p.write_bytes(keep)
    os.utime(p, (p.stat().st_mtime - 999, p.stat().st_mtime - 999))
    s = await scan(engine, settings)
    assert s.status == "completed" and s.files_missing == 0
    assert {f["status"] for f in await files(engine)} == {"present"}
    assert await scalar(engine, "SELECT count(*) FROM assets") == 2


async def test_overwrite_creates_new_asset_that_replaces_and_carries_user_data(engine, settings, user_id):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    await scan(engine, settings)
    old = await scalar(engine, "SELECT id FROM assets")
    async with engine.begin() as c:
        await c.execute(text("INSERT INTO tags (name) VALUES ('Grandma')"))
        await c.execute(
            text("""INSERT INTO asset_tags (asset_id, tag_id, source, status, decided_by, decided_at)
                                SELECT :a, id, 'human', 'confirmed', :u, now() FROM tags"""),
            {"a": old, "u": user_id},
        )
    make_image(root / "2020" / "a.jpg", 99, age=100)  # an outside program saved over it
    s = await scan(engine, settings)
    assert (s.files_changed, s.files_added, s.files_moved) == (1, 0, 0)
    a = await rows(engine, "SELECT id, replaces_id FROM assets ORDER BY id")
    assert len(a) == 2 and a[1]["replaces_id"] == old
    assert (await files(engine))[0]["asset_id"] == a[1]["id"]
    assert (
        await scalar(
            engine,
            "SELECT count(*) FROM asset_tags WHERE asset_id = :a AND decided_by IS NOT NULL",
            a=a[1]["id"],
        )
        == 1
    )
    assert await scalar(engine, "SELECT count(*) FROM jobs WHERE job_type = 'extract_metadata'") == 2


async def test_earlier_edit_with_original_moved_into_originals(engine, settings):
    root = settings.library_root
    p = root / "2020" / "05" / "IMG_1.jpg"
    make_image(p, 1)
    await scan(engine, settings)
    orig_asset = await scalar(engine, "SELECT id FROM assets")
    (root / "2020" / "05" / "[Originals]").mkdir()
    os.rename(p, root / "2020" / "05" / "[Originals]" / "IMG_1.jpg")
    make_image(p, 2, age=100)  # the edit, saved at the old path
    s = await scan(engine, settings)
    assert s.status == "completed"
    a = await rows(engine, "SELECT id, derived_from_id, derivation_kind, replaces_id FROM assets ORDER BY id")
    assert len(a) == 2
    edit = a[1]
    assert edit["derived_from_id"] == orig_asset and edit["derivation_kind"] == "earlier_edit"
    assert edit["replaces_id"] is None  # "made from" says more
    paths = {f["relative_path"]: f["asset_id"] for f in await files(engine)}
    assert paths["2020/05/[Originals]/IMG_1.jpg"] == orig_asset and paths["2020/05/IMG_1.jpg"] == edit["id"]
    # Stable on the next scan.
    s2 = await scan(engine, settings)
    assert (s2.files_added, s2.files_changed, s2.files_moved) == (0, 0, 0)


async def test_originals_pair_imported_fresh(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "IMG_2.jpg", 5)
    make_image(root / "2020" / "[Originals]" / "IMG_2.jpg", 6)
    make_image(root / "2020" / "[Originals]" / "lonely.jpg", 7)
    await scan(engine, settings)
    d = await rows(
        engine,
        """SELECT a.id, a.derived_from_id, f.file_name, f.folder_path FROM assets a
                              JOIN asset_files f ON f.asset_id = a.id ORDER BY a.id""",
    )
    derived = [r for r in d if r["derived_from_id"] is not None]
    assert (
        len(derived) == 1 and derived[0]["folder_path"] == "2020" and derived[0]["file_name"] == "IMG_2.jpg"
    )


async def test_file_that_vanishes_mid_scan(engine, settings, monkeypatch):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    make_image(root / "2020" / "b.jpg", 2)
    real = scanner_mod.hash_file

    def vanishing(s, rel, **kw):
        if rel.endswith("a.jpg"):
            os.remove(root / "2020" / "a.jpg")
        return real(s, rel, **kw)

    monkeypatch.setattr(scanner_mod, "hash_file", vanishing)
    s = await scan(engine, settings)
    assert s.status == "completed" and s.files_added == 1 and s.files_failed == 0
    assert [f["file_name"] for f in await files(engine)] == ["b.jpg"]


async def test_bad_file_is_recorded_and_the_scan_goes_on(engine, settings, monkeypatch):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    make_image(root / "2020" / "b.jpg", 2)
    (root / "2020" / "empty.jpg").write_bytes(b"")
    real = scanner_mod.hash_file

    def flaky(s, rel, **kw):
        if rel.endswith("a.jpg"):
            raise PermissionError
        return real(s, rel, **kw)

    monkeypatch.setattr(scanner_mod, "hash_file", flaky)
    s = await scan(engine, settings)
    assert s.status == "completed" and s.files_added == 1 and s.files_failed == 2
    codes = sorted(r["code"] for r in await rows(engine, "SELECT code FROM scan_issues"))
    assert codes == ["empty", "unreadable"]


async def test_file_still_being_written_is_not_hashed(engine, settings, monkeypatch):
    root = settings.library_root
    make_image(root / "2020" / "new.jpg", 1, age=0)  # modified just now
    make_image(root / "2020" / "old.jpg", 2)
    s = await scan_library(engine, settings, options=ScanOptions(quiet_seconds=5))
    assert s.files_added == 1 and s.extra["deferred"] == 1
    # Size changes while it is read.
    real = scanner_mod.hash_file
    target = root / "2020" / "grow.jpg"
    make_image(target, 3)

    def growing(s_, rel, **kw):
        h = real(s_, rel, **kw)
        if rel.endswith("grow.jpg"):
            raise scanner_mod.FileUnstable
        return h

    monkeypatch.setattr(scanner_mod, "hash_file", growing)
    s = await scan(engine, settings)
    assert s.extra["deferred"] == 1 and await scalar(engine, "SELECT count(*) FROM asset_files") == 2
    monkeypatch.setattr(scanner_mod, "hash_file", real)
    s = await scan(engine, settings)
    assert await scalar(engine, "SELECT count(*) FROM asset_files") == 3


async def test_changing_file_known_path_is_not_marked_missing(engine, settings):
    root = settings.library_root
    p = make_image(root / "2020" / "a.jpg", 1)
    await scan(engine, settings)
    make_image(p, 2, age=0)  # being rewritten right now
    s = await scan_library(engine, settings, options=ScanOptions(quiet_seconds=5))
    assert s.files_missing == 0 and s.extra["deferred"] == 1
    assert (await files(engine))[0]["status"] == "present"


async def test_unreachable_root_is_an_outage_not_deletion(engine, settings, tmp_path):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    await scan(engine, settings)
    hidden = tmp_path / "not-mounted"
    root.rename(hidden)
    s = await scan(engine, settings)
    assert (s.status, s.error, s.files_missing) == ("failed", "library_unavailable", 0)
    root.mkdir()  # mounted, but looks empty
    s = await scan(engine, settings)
    assert (s.status, s.error) == ("failed", "library_unavailable")
    # With allow_mass_missing an unreadable or empty root still fails: it is an outage.
    s = await scan(engine, settings, allow_mass_missing=True)
    assert (s.status, s.error) == ("failed", "library_unavailable")
    root.rmdir()
    hidden.rename(root)
    assert {f["status"] for f in await files(engine)} == {"present"}


async def test_root_with_other_content_but_no_year_folders(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    await scan(engine, settings)
    shutil.rmtree(root / "2020")
    (root / "lost+found").mkdir()
    s = await scan(engine, settings)
    assert (s.status, s.error) == ("failed", "library_unavailable")
    assert {f["status"] for f in await files(engine)} == {"present"}


async def test_mass_missing_protection(engine, settings):
    root = settings.library_root
    for i in range(5):
        make_image(root / "2020" / f"{i}.jpg", i)
    make_image(root / "2021" / "keep.jpg", 50)
    await scan(engine, settings)
    settings.scan_max_missing = 3
    for i in range(4):
        os.remove(root / "2020" / f"{i}.jpg")
    s = await scan(engine, settings)
    assert (s.status, s.error, s.files_missing) == ("failed", "too_many_missing", 0)
    assert {f["status"] for f in await files(engine)} == {"present"}
    s = await scan(engine, settings, allow_mass_missing=True)
    assert (s.status, s.files_missing) == ("completed", 4)
    # Within the limit it just works.
    os.remove(root / "2020" / "4.jpg")
    s = await scan(engine, settings)
    assert (s.status, s.files_missing) == ("completed", 1)


async def test_unreadable_directory_does_not_mark_its_files_missing(engine, settings, monkeypatch):
    root = settings.library_root
    make_image(root / "2020" / "locked" / "a.jpg", 1)
    make_image(root / "2020" / "open" / "b.jpg", 2)
    await scan(engine, settings)
    real = scanner_mod._list_dir

    def listing(path):
        if path.endswith("locked"):
            raise PermissionError
        return real(path)

    monkeypatch.setattr(scanner_mod, "_list_dir", listing)
    s = await scan(engine, settings)
    assert (s.status, s.files_missing, s.files_failed) == ("completed", 0, 1)
    assert {f["status"] for f in await files(engine)} == {"present"}


async def test_resume_after_a_crash_gives_the_same_result(engine, settings):
    root = settings.library_root
    for y in ("2019", "2020", "2021"):
        for sub in ("a", "b"):
            for i in range(3):
                make_image(root / y / sub / f"{i}.jpg", hash((y, sub, i)) % 100000)

    class Crash(BaseException):
        pass

    seen = []

    async def crash_after_four(rel):
        seen.append(rel)
        if len(seen) == 4:
            raise Crash

    with pytest.raises(Crash):
        await scan(engine, settings, options=ScanOptions(quiet_seconds=0, on_directory_done=crash_after_four))
    run = await scalar(engine, "SELECT id FROM scan_runs WHERE status = 'running'")
    assert run is not None
    part = await scalar(engine, "SELECT count(*) FROM asset_files")
    assert 0 < part < 18
    after = []

    async def record(rel):
        after.append(rel)

    s = await scan(engine, settings, options=ScanOptions(quiet_seconds=0, on_directory_done=record))
    assert s.run_id == run and s.status == "completed"
    assert s.files_seen >= 18 and await scalar(engine, "SELECT count(*) FROM asset_files") == 18
    assert len(after) < 9 + 3  # finished directories were not repeated
    assert await scalar(engine, "SELECT count(*) FROM scan_runs") == 1
    s3 = await scan(engine, settings)
    assert (s3.files_added, s3.files_changed, s3.files_moved, s3.files_missing) == (0, 0, 0, 0)


async def test_folder_scope_scan_only_decides_for_its_folder(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "x" / "a.jpg", 1)
    make_image(root / "2021" / "b.jpg", 2)
    await scan(engine, settings)
    os.remove(root / "2021" / "b.jpg")
    make_image(root / "2020" / "x" / "new.jpg", 3)
    s = await scan(engine, settings, folder_path="2020/x")
    assert (s.files_added, s.files_missing) == (1, 0)
    s = await scan(engine, settings)
    assert s.files_missing == 1


async def test_scan_never_changes_originals(engine, settings):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    make_image(root / "2020" / "[Originals]" / "a.jpg", 2)
    before = file_state(root)
    await scan(engine, settings)
    await scan(engine, settings)
    assert file_state(root) == before


async def test_pending_operation_makes_the_scan_leave_the_path_alone(engine, settings, user_id):
    root = settings.library_root
    make_image(root / "2020" / "a.jpg", 1)
    await scan(engine, settings)
    row = (await files(engine))[0]
    async with engine.begin() as c:
        await c.execute(
            text(
                """INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
               SELECT 'move_file', :f, '2020/a.jpg', '2020/z/a.jpg', content_hash, :u FROM assets"""
            ),
            {"f": row["id"], "u": user_id},
        )
    (root / "2020" / "z").mkdir()
    shutil.move(root / "2020" / "a.jpg", root / "2020" / "z" / "a.jpg")  # half-done move
    s = await scan(engine, settings)
    assert (s.files_moved, s.files_added, s.files_missing) == (0, 0, 0)
    assert (await files(engine))[0]["relative_path"] == "2020/a.jpg"


async def test_symlinked_folder_is_not_followed(engine, settings, tmp_path):
    outside = tmp_path / "outside"
    make_image(outside / "x.jpg", 1)
    (settings.library_root / "2020").mkdir()
    try:
        os.symlink(outside, settings.library_root / "2020" / "link", target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks here")
    s = await scan(engine, settings)
    assert s.files_added == 0


async def test_report_counts_only(engine, settings, capsys):
    root = settings.library_root
    make_image(root / "2020" / "secret name.jpg", 1)
    await scan(engine, settings)
    from backend.sync import report

    out = await report.build(engine, settings)
    assert "secret" not in str(out) and str(root) not in str(out)
    assert out["assets"] == 1
