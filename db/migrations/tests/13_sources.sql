\ir helpers.sql
-- The visibility condition the API uses for files (docs/architecture.md "Sources").
CREATE FUNCTION pg_temp.shown(p_file bigint) RETURNS boolean LANGUAGE sql AS $$
  SELECT NOT f.in_originals AND f.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
  FROM asset_files f WHERE f.id = p_file
$$;
BEGIN;
DO $$
DECLARE u bigint; lib bigint; s2 bigint; s3 bigint; root1 bigint; root2 bigint;
        y1 bigint; m1 bigint; o1 bigint; y2 bigint; t2 bigint;
        a bigint; b bigint; c bigint; f1 bigint; f2 bigint; f3 bigint; forig bigint; floc bigint;
        run bigint; op bigint; op2 bigint; st bigint; r record; n integer; rev integer;
BEGIN
  u := pg_temp.new_user('admin1', 'admin');

  -- The library is the first source: year folders from 1997, the old output layout, no path yet.
  SELECT id INTO lib FROM sources;
  PERFORM pg_temp.ok((SELECT scope = 'year_folders' AND first_year = 1997 AND output_dir = '' AND path IS NULL
                      FROM sources WHERE id = lib), 'the library is the first source');
  PERFORM pg_temp.ok((SELECT source_id FROM folders WHERE parent_id IS NULL) = lib, 'the old root folder is its root');
  root1 := (SELECT id FROM folders WHERE parent_id IS NULL AND source_id = lib);
  PERFORM pg_temp.ok(mm_only_source() = lib, 'one source: it is the default');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM folder_children(NULL)), 'a source without a path is not listed');

  -- The server fills the path at its first start.
  UPDATE sources SET path = '\\nas\family\Pics', path_key = '//nas/family/pics' WHERE id = lib;
  y1 := pg_temp.new_folder('', '2015');
  m1 := pg_temp.new_folder('2015', '07');
  o1 := pg_temp.new_folder('2015/07', '[Originals]');
  a := pg_temp.new_asset('src a');
  b := pg_temp.new_asset('src b', a);
  f1 := pg_temp.new_file(a, m1, 'IMG_1.JPG');
  forig := pg_temp.new_file(a, o1, 'IMG_1.JPG');
  PERFORM pg_temp.ok((SELECT source_id FROM asset_files WHERE id = f1) = lib, 'a file takes the source of its folder');
  PERFORM pg_temp.ok(pg_temp.shown(f1), 'a normal file is shown');
  PERFORM pg_temp.ok(NOT pg_temp.shown(forig), 'an [Originals] file is hidden');
  INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, root)
  VALUES (b, m1, '2015/07', 'IMG_1_topaz.JPG', 300, 1, 'local') RETURNING id INTO floc;

  -- A second source: everything below D:\Scans, its own output tree and root folder.
  INSERT INTO sources (name, path, path_key, created_by) VALUES ('Scans', 'D:\Scans', 'd:/scans', u) RETURNING id INTO s2;
  PERFORM pg_temp.ok((SELECT scope = 'everything' AND first_year IS NULL AND output_dir = 'sources/' || s2
                      FROM sources WHERE id = s2), 'a new source takes everything, in its own output folder');
  SELECT id INTO root2 FROM folders WHERE parent_id IS NULL AND source_id = s2;
  PERFORM pg_temp.ok(root2 IS NOT NULL AND (SELECT relative_path FROM folders WHERE id = root2) = '', 'it gets a root folder');
  PERFORM pg_temp.ok(mm_only_source() IS NULL, 'two sources: no default');

  -- Paths: keys are absolute, without a trailing separator; nested or equal folders are refused.
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('x', 'D:\Scans\Old', 'd:/scans/old')$q$, '23P01', 'inside a source');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('x', 'D:\', 'd:')$q$, '23P01', 'containing a source');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('x', '\\NAS\family', '//nas/family')$q$, '23P01', 'a share above the library');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('x', 'd:\scans', 'd:/scans')$q$, '23P01', 'the same folder');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('x', 'E:\Scans\', 'e:/scans/')$q$, '23514', 'no trailing separator');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('x', 'E:\A', 'E:/a')$q$, '23514', 'drive letters in lower case');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('x', 'Scans', 'scans')$q$, '23514', 'relative paths are refused');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('x', '\\host', '//host')$q$, '23514', 'a host alone is not a folder');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('x', '/', '')$q$, '23514', 'not the file system root');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name) VALUES ('x')$q$, '23514', 'a new source needs a path');
  INSERT INTO sources (name, path, path_key) VALUES ('Scans 2', 'D:\Scans2', 'd:/scans2') RETURNING id INTO s3;
  PERFORM pg_temp.ok(s3 IS NOT NULL, 'a sibling whose name starts the same is not inside');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('scans', 'E:\x', 'e:/x')$q$, '23505', 'names are unique, ignoring case');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key, scope) VALUES ('y', 'E:\y', 'e:/y', 'year_folders')$q$, '23514', 'year rule needs a first year');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key, first_year) VALUES ('y', 'E:\y', 'e:/y', 2000)$q$, '23514', 'everything has no first year');
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key, output_dir) VALUES ('y', 'E:\y', 'e:/y', 'files')$q$, '23514', 'output_dir is not chosen');
  PERFORM pg_temp.fails(format($q$UPDATE sources SET output_dir = 'sources/999' WHERE id = %s$q$, s2), '23001', 'output_dir never changes');
  rev := (SELECT revision FROM sources WHERE id = s2);
  UPDATE sources SET name = 'Old scans' WHERE id = s2;
  PERFORM pg_temp.ok((SELECT revision FROM sources WHERE id = s2) = rev + 1, 'a change bumps the revision');

  -- Folders and files belong to one source; the same relative path may exist in each.
  INSERT INTO folders (parent_id, parent_path, name) VALUES (root2, '', '2015') RETURNING id INTO y2;
  PERFORM pg_temp.ok((SELECT source_id FROM folders WHERE id = y2) = s2, 'a subfolder takes its parent''s source');
  INSERT INTO folders (parent_id, parent_path, name) VALUES (y2, '2015', 'Trip') RETURNING id INTO t2;
  f2 := pg_temp.new_file(a, t2, 'IMG_1.JPG');
  PERFORM pg_temp.ok((SELECT source_id FROM asset_files WHERE id = f2) = s2, 'a copy of the same photo in the second source');
  c := pg_temp.new_asset('src c');
  INSERT INTO folders (parent_id, parent_path, name) VALUES (y2, '2015', '07');
  f3 := pg_temp.new_file(c, (SELECT id FROM folders WHERE source_id = s2 AND path_key = '2015/07'), 'IMG_1.JPG');
  PERFORM pg_temp.ok((SELECT count(*) FROM asset_files WHERE path_key = '2015/07/img_1.jpg' AND root = 'library') = 2,
    'one path in each source');
  PERFORM pg_temp.fails(format($q$UPDATE asset_files SET folder_id = %s, folder_path = '2015/07' WHERE id = %s$q$, m1, f3),
    '23503', 'a file cannot move to another source');
  PERFORM pg_temp.fails(format($q$UPDATE asset_files SET source_id = %s WHERE id = %s$q$, lib, f3), '23001', 'nor change its source');
  PERFORM pg_temp.fails(format($q$UPDATE folders SET parent_id = %s, parent_path = '2015' WHERE id = %s$q$, y1, t2),
    '23503', 'a folder cannot move to another source');
  PERFORM pg_temp.fails(format($q$UPDATE folders SET source_id = %s WHERE id = %s$q$, lib, y2), '23001', 'nor change its source');
  PERFORM pg_temp.fails(format($q$INSERT INTO folders (source_id, name) VALUES (%s, '')$q$, s2), '23505', 'one root per source');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, source_id)
    VALUES (%s, %s, '2015/Trip', 'x.jpg', 1, 1, %s)$q$, c, t2, lib), '23503', 'a file is in the source of its folder');

  -- Renaming a folder to [Originals] hides its files in any source, and back.
  UPDATE folders SET name = '[Originals]' WHERE id = t2;
  PERFORM pg_temp.ok(NOT pg_temp.shown(f2), 'a renamed folder hides its files');
  UPDATE folders SET name = 'Trip' WHERE id = t2;
  PERFORM pg_temp.ok(pg_temp.shown(f2), 'and shows them again');

  -- Folder tree: the top level lists each source in use with its name and totals.
  SELECT count(*) INTO n FROM folder_children(NULL);
  PERFORM pg_temp.ok(n = 3, format('three sources at the top (got %s)', n));
  SELECT * INTO r FROM folder_children(NULL) WHERE source_id = s2;
  PERFORM pg_temp.ok(r.id = root2 AND r.name = 'Old scans' AND r.parent_id IS NULL AND r.relative_path = '',
    'a source is listed by its name');
  PERFORM pg_temp.ok(r.folder_count = 1 AND r.total_file_count = 2 AND r.asset_count = 0, 'with the totals of the whole source');
  SELECT * INTO r FROM folder_children(NULL) WHERE source_id = lib;
  PERFORM pg_temp.ok(r.total_file_count = 1 AND r.total_local_file_count = 1, 'library totals, without its [Originals]');
  PERFORM pg_temp.ok((SELECT count(*) FROM folder_children(root1)) = 1, 'below a root, as before');
  PERFORM pg_temp.ok((SELECT source_id FROM folder_children(root2)) = s2, 'children carry their source');

  -- Scans read one source; a folder scan names a folder of it.
  INSERT INTO scan_runs (folder_id) VALUES (t2) RETURNING id INTO run;
  PERFORM pg_temp.ok((SELECT source_id FROM scan_runs WHERE id = run) = s2, 'a folder scan takes the folder''s source');
  PERFORM pg_temp.fails(format('UPDATE scan_runs SET source_id = %s WHERE id = %s', lib, run), '23001', 'a scan keeps its source');
  -- While it runs, the source can be neither moved nor removed.
  PERFORM pg_temp.fails(format($q$UPDATE sources SET removed_at = now() WHERE id = %s$q$, s2), '55006', 'not removed while scanned');
  PERFORM pg_temp.fails(format($q$UPDATE sources SET path = 'E:\Scans', path_key = 'e:/scans' WHERE id = %s$q$, s2), '55006', 'not moved while scanned');
  UPDATE scan_runs SET status = 'completed', finished_at = now() WHERE id = run;
  PERFORM pg_temp.fails('INSERT INTO scan_runs DEFAULT VALUES', '23502', 'with two sources a scan must name one');
  PERFORM pg_temp.fails(format('INSERT INTO scan_runs (folder_id, source_id) VALUES (%s, %s)', t2, lib), '23503', 'folder and source agree');
  INSERT INTO scan_runs (source_id) VALUES (lib) RETURNING id INTO run;
  UPDATE scan_runs SET status = 'failed', error = 'library_unavailable', finished_at = now() WHERE id = run;

  -- File operations stay inside one source.
  INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
  VALUES ('move_file', f3, '2015/07/IMG_1.JPG', '2015/IMG_1.JPG', sha256('src c'), u) RETURNING id INTO op;
  PERFORM pg_temp.ok((SELECT source_id FROM fs_operations WHERE id = op) = s2, 'a move takes its file''s source');
  PERFORM pg_temp.ok((SELECT count(*) FROM suppression_tokens WHERE fs_operation_id = op AND source_id = s2) = 2, 'tokens name the source');
  INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
  VALUES ('move_file', f1, '2015/07/IMG_1.JPG', '2015/IMG_1.JPG', sha256('src a'), u) RETURNING id INTO op2;
  PERFORM pg_temp.ok((SELECT source_id FROM fs_operations WHERE id = op2) = lib, 'the same destination may be pending in each source');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by, source_id)
    VALUES ('move_file', %s, '2015/Trip/IMG_1.JPG', '2015/IMG_1b.JPG', %L, %s, %s)$q$, f2, sha256('src a'), u, lib),
    '23514', 'a file of one source cannot be moved in another');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, dest_path, requested_by) VALUES ('create_folder', '2015/New', %s)$q$, u),
    '23502', 'a folder operation must name its source');
  INSERT INTO fs_operations (operation, dest_path, requested_by, source_id) VALUES ('create_folder', '2015/New', u, s2);
  -- An undo stays in the source of what it undoes.
  UPDATE fs_operations SET status = 'done', finished_at = now() WHERE id = op;
  INSERT INTO fs_batches (action, undoes_id, requested_by)
  SELECT 'undo', batch_id, u FROM fs_operations WHERE id = op RETURNING id INTO st;
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, batch_id, undoes_id, asset_file_id, source_path, dest_path, content_hash, requested_by, source_id)
    VALUES ('move_file', %s, %s, %s, '2015/IMG_1.JPG', '2015/07/IMG_1.JPG', %L, %s, %s)$q$, st, op, f3, sha256('src c'), u, lib),
    '23514', 'an undo cannot name another source');
  INSERT INTO fs_operations (operation, batch_id, undoes_id, asset_file_id, source_path, dest_path, content_hash, requested_by)
  VALUES ('move_file', st, op, f3, '2015/IMG_1.JPG', '2015/07/IMG_1.JPG', sha256('src c'), u) RETURNING id INTO op;
  PERFORM pg_temp.ok((SELECT source_id FROM fs_operations WHERE id = op) = s2, 'an undo takes the source of what it undoes');
  -- A pending operation also keeps the source from being removed.
  PERFORM pg_temp.fails(format($q$UPDATE sources SET removed_at = now() WHERE id = %s$q$, s2), '55006', 'not removed with pending operations');
  UPDATE fs_operations SET status = 'failed', error_code = 'io_error', finished_at = now() WHERE source_id = s2 AND status = 'pending';

  -- Removing a source hides its files and keeps every row; it leaves the top level.
  INSERT INTO sets (owner_id, name) VALUES (u, 'Trip') RETURNING id INTO st;
  INSERT INTO set_items (set_id, asset_id, position, added_by) VALUES (st, c, 1, u);
  UPDATE sources SET removed_at = now(), removed_by = u WHERE id = s2;
  PERFORM pg_temp.ok(NOT pg_temp.shown(f2) AND NOT pg_temp.shown(f3), 'every file of a removed source is hidden');
  PERFORM pg_temp.ok(pg_temp.shown(f1) AND NOT pg_temp.shown(forig), 'other sources are unchanged');
  PERFORM pg_temp.ok((SELECT revision FROM asset_files WHERE id = f3) = 1, 'removing writes no file row');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM folder_children(NULL) WHERE source_id = s2), 'a removed source is not listed');
  PERFORM pg_temp.ok((SELECT count(*) FROM asset_files WHERE source_id = s2) = 2 AND EXISTS (SELECT 1 FROM set_items WHERE asset_id = c)
    AND EXISTS (SELECT 1 FROM folders WHERE id = t2), 'nothing is deleted');
  PERFORM pg_temp.fails(format('DELETE FROM sources WHERE id = %s', s2), '23503', 'a source row is never deleted');
  -- Its folder may now be the inside of a new source; then it cannot come back until that goes.
  INSERT INTO sources (name, path, path_key) VALUES ('Old trips', 'D:\Scans\Trips', 'd:/scans/trips') RETURNING id INTO s3;
  PERFORM pg_temp.fails(format($q$UPDATE sources SET removed_at = NULL, removed_by = NULL WHERE id = %s$q$, s2), '23P01',
    'a removed source overlapping one in use cannot come back');
  UPDATE sources SET removed_at = now() WHERE id = s3;
  PERFORM pg_temp.fails($q$INSERT INTO sources (name, path, path_key) VALUES ('Again', 'd:\scans\trips', 'd:/scans/trips')$q$, '23505',
    'the same folder again is the same row, restored');
  -- Restoring shows the files again, except [Originals].
  UPDATE sources SET removed_at = NULL, removed_by = NULL WHERE id = s2;
  PERFORM pg_temp.ok(pg_temp.shown(f2) AND pg_temp.shown(f3), 'a restored source shows its files');
  UPDATE folders SET name = '[originals]' WHERE id = t2;
  PERFORM pg_temp.ok(NOT pg_temp.shown(f2) AND pg_temp.shown(f3), 'an [Originals] file stays hidden in a restored source');
END $$;
ROLLBACK;
