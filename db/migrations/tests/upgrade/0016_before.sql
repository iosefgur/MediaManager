-- Runs on a database migrated up to 0015 and is committed: rows as an existing library has them.
-- 0016_after.sql checks them after migration 0016. All data is synthetic.
\ir ../helpers.sql
DO $$
DECLARE u bigint; m bigint; o bigint; a bigint; b bigint; d bigint; e bigint; g bigint; run bigint;
BEGIN
  u := pg_temp.new_user('upgrade_admin', 'admin');
  PERFORM pg_temp.new_folder('', '2015');
  m := pg_temp.new_folder('2015', '07');
  o := pg_temp.new_folder('2015/07', '[Originals]');
  a := pg_temp.new_asset('upgrade a');
  b := pg_temp.new_asset('upgrade b', a);
  PERFORM pg_temp.new_file(b, m, 'IMG_1.JPG');
  PERFORM pg_temp.new_file(a, o, 'IMG_1.JPG');
  d := pg_temp.new_asset('upgrade d');
  UPDATE assets SET derived_from_id = b, derivation_kind = 'external_edit' WHERE id = d;
  INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, root)
  VALUES (d, m, '2015/07', 'IMG_1_topaz.JPG', 300, 1, 'local');
  g := pg_temp.new_file(pg_temp.new_asset('upgrade gone'), m, 'GONE.JPG');
  UPDATE asset_files SET status = 'missing', missing_since = now() WHERE id = g;

  -- A whole-library scan that added one photo, and a finished folder scan.
  INSERT INTO scan_runs DEFAULT VALUES RETURNING id INTO run;
  e := pg_temp.new_asset('upgrade e');
  PERFORM pg_temp.new_file(e, m, 'NEW.JPG');
  INSERT INTO scan_assets VALUES (run, e, 'added');
  UPDATE scan_runs SET status = 'completed', finished_at = now() WHERE id = run;
  INSERT INTO scan_runs (folder_id, status, finished_at) VALUES (m, 'completed', now());

  -- File operations: one done, one pending in the library (with its token), one pending local file.
  INSERT INTO fs_operations (operation, dest_path, requested_by) VALUES ('create_folder', '2015/Done', u);
  UPDATE fs_operations SET status = 'done', finished_at = now() WHERE dest_path = '2015/Done';
  INSERT INTO fs_operations (operation, dest_path, requested_by) VALUES ('create_folder', '2015/Pending', u);
  INSERT INTO fs_operations (operation, dest_path, dest_root, content_hash, requested_by)
  VALUES ('create_file', '2015/07/IMG_1_comfy.JPG', 'local', sha256('upgrade c'), u);
END $$;
