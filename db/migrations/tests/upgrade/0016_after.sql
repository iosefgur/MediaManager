-- After 0016: every existing row belongs to the first source, and nothing else changed.
\ir ../helpers.sql
BEGIN;
DO $$
DECLARE lib bigint; r record; n integer;
BEGIN
  PERFORM pg_temp.ok((SELECT count(*) FROM sources) = 1, 'one source after the upgrade');
  SELECT id INTO lib FROM sources;
  PERFORM pg_temp.ok((SELECT scope = 'year_folders' AND first_year = 1997 AND output_dir = '' AND path IS NULL
                      AND removed_at IS NULL FROM sources WHERE id = lib), 'the library keeps its rule and output layout');

  -- Folders and files: all in the library source, paths and keys as before.
  PERFORM pg_temp.ok((SELECT count(*) FROM folders) = 4 AND NOT EXISTS (SELECT 1 FROM folders WHERE source_id <> lib),
    'every folder is in the library');
  PERFORM pg_temp.ok((SELECT string_agg(relative_path, ',' ORDER BY relative_path) FROM folders)
    = ',2015,2015/07,2015/07/[Originals]', 'folder paths unchanged');
  PERFORM pg_temp.ok((SELECT count(*) FROM asset_files) = 5 AND NOT EXISTS (SELECT 1 FROM asset_files WHERE source_id <> lib),
    'every file is in the library');
  PERFORM pg_temp.ok((SELECT string_agg(root || ':' || path_key || ':' || status, ',' ORDER BY root, path_key) FROM asset_files)
    = 'library:2015/07/[originals]/img_1.jpg:present,library:2015/07/gone.jpg:missing,library:2015/07/img_1.jpg:present,'
      'library:2015/07/new.jpg:present,local:2015/07/img_1_topaz.jpg:present', 'file roots, paths and status unchanged');
  PERFORM pg_temp.ok((SELECT count(*) FROM asset_files f
                      WHERE NOT (NOT f.in_originals AND f.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL))) = 1,
    'the visibility condition hides only the original, as before');
  PERFORM pg_temp.ok((SELECT bool_and(revision = 1) FROM asset_files WHERE status = 'present'), 'no file revision changed');

  -- Scans, their photos and file operations.
  PERFORM pg_temp.ok((SELECT count(*) FROM scan_runs) = 2 AND NOT EXISTS (SELECT 1 FROM scan_runs WHERE source_id <> lib),
    'every scan is of the library');
  PERFORM pg_temp.ok((SELECT count(*) FROM scan_runs WHERE folder_id IS NOT NULL) = 1, 'the folder scan keeps its folder');
  PERFORM pg_temp.ok((SELECT count(*) FROM scan_assets) = 1, 'scan photos kept');
  PERFORM pg_temp.ok((SELECT count(*) FROM fs_operations) = 3 AND NOT EXISTS (SELECT 1 FROM fs_operations WHERE source_id <> lib),
    'every operation is in the library');
  PERFORM pg_temp.ok((SELECT count(*) FROM fs_operations WHERE status = 'pending') = 2, 'pending operations stay pending');
  PERFORM pg_temp.ok((SELECT count(*) FROM suppression_tokens) = 2 AND NOT EXISTS (SELECT 1 FROM suppression_tokens WHERE source_id <> lib),
    'tokens are kept (the done one expires soon), for the library');

  -- Totals below the root are as before; the top level is empty until the server sets the path.
  SELECT * INTO r FROM folder_children(1);
  PERFORM pg_temp.ok(r.relative_path = '2015' AND r.total_file_count = 2 AND r.total_local_file_count = 1 AND r.folder_count = 1,
    'totals of the year unchanged');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM folder_children(NULL)), 'no top level before the path is set');

  -- Callers that name no source keep working while there is one.
  INSERT INTO scan_runs DEFAULT VALUES;
  PERFORM pg_temp.ok((SELECT source_id FROM scan_runs WHERE status = 'running') = lib, 'a scan without a source is of the library');
  INSERT INTO fs_operations (operation, dest_path, requested_by)
  SELECT 'create_folder', '2015/Later', id FROM users LIMIT 1;
  PERFORM pg_temp.ok((SELECT source_id FROM fs_operations WHERE dest_path = '2015/Later') = lib, 'an operation without a source is in the library');

  -- The server fills the path at its next start; then the library is the top level.
  UPDATE sources SET path = '\\nas\family\Pics', path_key = '//nas/family/pics' WHERE id = lib;
  SELECT count(*) INTO n FROM folder_children(NULL);
  SELECT * INTO r FROM folder_children(NULL);
  PERFORM pg_temp.ok(n = 1 AND r.id = 1 AND r.name = 'Photo library' AND r.total_file_count = 2 AND r.folder_count = 1,
    'the library is listed at the top with its totals');
END $$;
ROLLBACK;
