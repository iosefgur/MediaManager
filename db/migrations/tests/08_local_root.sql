\ir helpers.sql
BEGIN;
DO $$
DECLARE u bigint; y bigint; m bigint; o bigint; a bigint; b bigint; d bigint; lib bigint; loc bigint;
        op bigint; op2 bigint; r record; n integer;
BEGIN
  u := pg_temp.new_user('admin1', 'admin');
  y := pg_temp.new_folder('', '2015');
  m := pg_temp.new_folder('2015', '07');
  o := pg_temp.new_folder('2015/07', '[Originals]');

  -- Derivation kinds: the earlier edit of an `[Originals]` pair, and the app's own two.
  a := pg_temp.new_asset('a');
  b := pg_temp.new_asset('b', a);
  PERFORM pg_temp.ok((SELECT derivation_kind FROM assets WHERE id = b) = 'earlier_edit', 'earlier_edit is a kind');
  PERFORM pg_temp.fails(format($q$UPDATE assets SET derivation_kind = 'other_edit' WHERE id = %s$q$, b),
    '23514', 'unknown derivation kinds are refused');
  d := pg_temp.new_asset('d');
  UPDATE assets SET derived_from_id = a, derivation_kind = 'external_edit' WHERE id = d;

  -- Files: the same path may exist once in each root.
  lib := pg_temp.new_file(a, m, 'IMG_1.JPG');
  PERFORM pg_temp.ok((SELECT root FROM asset_files WHERE id = lib) = 'library', 'files are in the library by default');
  INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, root)
  VALUES (d, m, '2015/07', 'IMG_1_photoshop.JPG', 300, 1, 'local') RETURNING id INTO loc;
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, root)
    VALUES (%s, %s, '2015/07', 'img_1_PHOTOSHOP.jpg', 1, 1, 'local')$q$, d, m), '23505', 'one row per path in the local root');
  PERFORM pg_temp.new_file(b, m, 'img_1_photoshop.jpg');     -- a NAS file of the same name later
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, root)
    VALUES (%s, %s, '2015/07', 'x.jpg', 1, 1, 'elsewhere')$q$, d, m), '23514', 'two roots only');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, root)
    VALUES (%s, %s, '2015/07/[Originals]', 'x.jpg', 1, 1, 'local')$q$, d, o), '23514', 'nothing local in [Originals]');
  PERFORM pg_temp.fails(format($q$UPDATE folders SET name = '[originals]' WHERE id = %s$q$, m),
    '23514', 'nor by renaming its folder');
  PERFORM pg_temp.ok(NOT (SELECT in_originals FROM asset_files WHERE id = loc), 'a local file is visible');

  -- Folder totals: photos of both roots; files and bytes per root.
  UPDATE asset_files SET byte_size = 5000 WHERE id = lib;
  SELECT * INTO r FROM folder_children(y) WHERE id = m;
  PERFORM pg_temp.ok(r.asset_count = 3, format('three photos shown in the folder (got %s)', r.asset_count));
  PERFORM pg_temp.ok(r.total_file_count = 2 AND r.total_bytes = 6000, 'library totals match the NAS');
  PERFORM pg_temp.ok(r.total_local_file_count = 1 AND r.total_local_bytes = 300, 'local totals');
  SELECT * INTO r FROM folder_children(1) WHERE id = y;
  PERFORM pg_temp.ok(r.total_file_count = 2 AND r.total_local_file_count = 1, 'totals add up the tree');
  UPDATE asset_files SET status = 'missing', missing_since = now() WHERE id = loc;
  PERFORM pg_temp.ok((SELECT total_local_file_count FROM folder_children(y) WHERE id = m) = 0, 'missing local files do not count');
  UPDATE asset_files SET status = 'present', missing_since = NULL WHERE id = loc;

  -- File operations: derived files may be created locally, without suppression tokens.
  INSERT INTO fs_operations (operation, dest_path, dest_root, content_hash, requested_by)
  VALUES ('create_file', '2015/07/IMG_1_topaz.JPG', 'local', sha256('t'), u) RETURNING id INTO op;
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM suppression_tokens WHERE fs_operation_id = op), 'no token for a local path');
  PERFORM pg_temp.ok((SELECT batch_id IS NULL FROM fs_operations WHERE id = op), 'derived files are not undoable');
  INSERT INTO fs_operations (operation, dest_path, content_hash, requested_by)
  VALUES ('create_file', '2015/07/IMG_1_topaz.JPG', sha256('t'), u) RETURNING id INTO op2;
  SELECT count(*) INTO n FROM suppression_tokens WHERE fs_operation_id = op2;
  PERFORM pg_temp.ok(n = 1, 'a library path still gets its token, also while the same local path is pending');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, dest_path, dest_root, content_hash, requested_by)
    VALUES ('create_file', '2015/07/img_1_TOPAZ.jpg', 'local', %L, %s)$q$, sha256('t'), u), '23505',
    'one pending operation per local destination');

  -- Moves, renames and folders stay in the library: they never touch a local file.
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
    VALUES ('move_file', %s, '2015/07/IMG_1_photoshop.JPG', '2015/IMG_1_photoshop.JPG', %L, %s)$q$, loc, sha256('d'), u),
    '23514', 'a local file cannot be moved as a library file');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, asset_file_id, source_path, source_root, dest_path, content_hash, requested_by)
    VALUES ('move_file', %s, '2015/07/IMG_1_photoshop.JPG', 'local', '2015/IMG_1_photoshop.JPG', %L, %s)$q$, loc, sha256('d'), u),
    '23514', 'no moves out of the local root yet');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, dest_root, content_hash, requested_by)
    VALUES ('move_file', %s, '2015/07/IMG_1.JPG', '2015/IMG_1.JPG', 'local', %L, %s)$q$, lib, sha256('a'), u),
    '23514', 'no moves into the local root');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, dest_path, dest_root, requested_by)
    VALUES ('create_folder', '2015/New', 'local', %s)$q$, u), '23514', 'no local folder operations');
  INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
  VALUES ('move_file', lib, '2015/07/IMG_1.JPG', '2015/IMG_1.JPG', sha256('a'), u) RETURNING id INTO op;
  SELECT count(*) INTO n FROM suppression_tokens WHERE fs_operation_id = op;
  PERFORM pg_temp.ok(n = 2, 'a library move still gets both tokens');

  -- Scan issues name their root.
  INSERT INTO scan_runs DEFAULT VALUES;
  INSERT INTO scan_issues (scan_run_id, relative_path, code, root)
  SELECT id, '2015/07/x.jpg', 'unreadable', 'local' FROM scan_runs;
  PERFORM pg_temp.ok((SELECT count(*) FROM scan_issues WHERE root = 'local') = 1, 'local scan issue');
END $$;
ROLLBACK;
