\ir helpers.sql
BEGIN;
DO $$
DECLARE u bigint; a bigint; b bigint; c bigint; y bigint; d bigint; f bigint; f2 bigint; op bigint; n integer;
BEGIN
  -- Accounts and audit log.
  u := pg_temp.new_user('admin1', 'admin');
  PERFORM pg_temp.fails($q$SELECT pg_temp.new_user('admin2', 'admin')$q$, '23505', 'only one active admin');
  PERFORM pg_temp.fails($q$SELECT pg_temp.new_user('ADMIN1')$q$, '23505', 'usernames ignore case');
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (u, 'test', 'user');
  PERFORM pg_temp.fails('UPDATE audit_log SET action = ''x''', '23001', 'audit log is append-only');
  PERFORM pg_temp.fails('DELETE FROM audit_log', '23001', 'audit log cannot be deleted');

  -- Assets: identity and the two kinds of relation.
  a := pg_temp.new_asset('a');
  PERFORM pg_temp.fails($q$SELECT pg_temp.new_asset('a')$q$, '23505', 'content_hash is unique');
  PERFORM pg_temp.fails($q$UPDATE assets SET content_hash = sha256('z')$q$, '23001', 'content_hash is immutable');
  PERFORM pg_temp.fails($q$INSERT INTO assets (content_hash, byte_size, mime_type) VALUES ('\x00', 1, 'image/jpeg')$q$,
    '23514', 'hash length');
  PERFORM pg_temp.fails($q$INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
    VALUES ('audio', sha256('v'), 1, 'audio/mpeg')$q$, '23514', 'images and videos only (0017)');
  b := pg_temp.new_asset('b', p_derived => a);
  c := pg_temp.new_asset('c', p_derived => a, p_replaces => b);   -- edited twice by an earlier program
  PERFORM pg_temp.fails(format($q$UPDATE assets SET derived_from_id = %s, derivation_kind = 'earlier_edit' WHERE id = %s$q$, c, a),
    '23514', 'derived_from loop');
  PERFORM pg_temp.fails(format('UPDATE assets SET replaces_id = %s WHERE id = %s', c, a), '23001', 'replaces_id only on insert');
  PERFORM pg_temp.fails(format($q$SELECT pg_temp.new_asset('d', %s, %s)$q$, a, a), '23514',
    'the same asset cannot be both derived from and replaced');
  UPDATE assets SET replaces_id = NULL WHERE id = c;

  -- Folders and files: generated paths, case and Unicode lookups, uniqueness.
  y := pg_temp.new_folder('', '2020');
  d := pg_temp.new_folder('2020', 'Trip');
  PERFORM pg_temp.new_folder('2020/trip', '[Originals]');
  PERFORM pg_temp.ok((SELECT is_originals FROM folders WHERE path_key = '2020/trip/[originals]'), 'originals folder flag');
  PERFORM pg_temp.fails($q$INSERT INTO folders (name) VALUES ('')$q$, '23505', 'one library root');
  PERFORM pg_temp.fails($q$SELECT pg_temp.new_folder('2020', 'a/b')$q$, '23514', 'separator in a folder name');
  PERFORM pg_temp.fails($q$SELECT pg_temp.new_folder('2020', '..')$q$, '23514', 'dot segment');
  f := pg_temp.new_file(a, d, 'IMG_1.JPG');
  f2 := pg_temp.new_file(a, y, 'Copy.JPG');    -- duplicate copy: one asset, two files
  PERFORM pg_temp.ok((SELECT relative_path = '2020/Trip/IMG_1.JPG' AND path_key = '2020/trip/img_1.jpg'
    FROM asset_files WHERE id = f), 'case is stored, and ignored for lookup');
  PERFORM pg_temp.fails(format($q$SELECT pg_temp.new_file(%s, %s, 'img_1.jpg')$q$, b, d), '23505', 'paths are case-insensitive');
  PERFORM pg_temp.new_file(b, d, U&'Cafe\0301.jpg');
  PERFORM pg_temp.fails(format($q$SELECT pg_temp.new_file(%s, %s, U&'Caf\00E9.jpg')$q$, c, d), '23505', 'NFC and NFD are one path');
  PERFORM pg_temp.ok(EXISTS (SELECT 1 FROM asset_files WHERE file_name = U&'Cafe\0301.jpg'), 'stored name keeps its form');
  PERFORM pg_temp.ok(mm_search_key(U&'\05E9\05C1\05B8\05DC\05D5\05B9\05DD\200F') = U&'\05E9\05DC\05D5\05DD',
    'Hebrew points and direction marks are ignored in search');
  PERFORM pg_temp.ok(cardinality(show_trgm(U&'\05E9\05DC\05D5\05DD')) > 0, 'the database locale supports Hebrew trigrams');
  PERFORM pg_temp.fails(format('UPDATE asset_files SET folder_path = ''elsewhere'' WHERE id = %s', f), '23503', 'folder_path must match');
  PERFORM pg_temp.fails(format('UPDATE asset_files SET status = ''missing'' WHERE id = %s', f), '23514', 'missing needs missing_since');

  -- Renaming a folder reaches files two levels down.
  UPDATE folders SET name = '2021' WHERE id = y;
  PERFORM pg_temp.ok((SELECT relative_path = '2021/Trip/IMG_1.JPG' AND revision = 2 FROM asset_files WHERE id = f),
    'folder rename cascades');
  PERFORM pg_temp.ok(EXISTS (SELECT 1 FROM folders WHERE path_key = '2021/trip/[originals]'), 'nested folder follows');

  -- File operations and suppression tokens.
  PERFORM lock_paths('b/x.jpg', 'a/y.jpg', NULL);
  INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
  VALUES ('move_file', f, '2021/Trip/IMG_1.JPG', '2021/IMG_1.JPG', sha256('a'), u) RETURNING id INTO op;
  SELECT count(*) INTO n FROM suppression_tokens WHERE fs_operation_id = op AND expires_at > now()
    AND path_key IN ('2021/trip/img_1.jpg', '2021/img_1.jpg');
  PERFORM pg_temp.ok(n = 2, 'tokens are created with the operation');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
    VALUES ('move_file', %s, '2021/Copy.JPG', '2021/img_1.jpg', sha256('a'), %s)$q$, f2, u), '23505', 'one pending operation per destination');
  PERFORM pg_temp.fails(format('UPDATE fs_operations SET status = ''done'' WHERE id = %s', op), '23514', 'done needs finished_at');
  UPDATE asset_files SET folder_id = y, folder_path = '2021' WHERE id = f;
  UPDATE fs_operations SET status = 'done', finished_at = now() WHERE id = op;
  PERFORM pg_temp.ok((SELECT max(expires_at) <= now() + interval '30 seconds' FROM suppression_tokens), 'tokens shorten when done');
  PERFORM pg_temp.ok((SELECT asset_id = a AND revision = 3 FROM asset_files WHERE id = f), 'a move keeps the asset');

  -- One scan at a time.
  INSERT INTO scan_runs DEFAULT VALUES;
  PERFORM pg_temp.fails('INSERT INTO scan_runs DEFAULT VALUES', '23505', 'one running scan');
END $$;
ROLLBACK;
