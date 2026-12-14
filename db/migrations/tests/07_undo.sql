\ir helpers.sql
BEGIN;
DO $$
DECLARE u bigint; v bigint; y bigint; a bigint; b bigint; f bigint; j bigint; mv bigint; un bigint;
        op bigint; op2 bigint; cf bigint; ch bigint; t1 bigint; t2 bigint; t3 bigint; t4 bigint;
        s bigint; sv bigint; p bigint; r record;
BEGIN
  u := pg_temp.new_user('admin1', 'admin'); v := pg_temp.new_user('member1');
  y := pg_temp.new_folder('', '2020');
  a := pg_temp.new_asset('a'); b := pg_temp.new_asset('b');
  f := pg_temp.new_file(a, y, 'IMG_1.JPG');

  -- ---- File batches
  -- A move job: its operations join the batch made for the job.
  j := enqueue_job('move_files', 'request:test', NULL, '{}', NULL, u);
  INSERT INTO fs_batches (action, job_id, requested_by) VALUES ('move', j, u) RETURNING id INTO mv;
  INSERT INTO fs_operations (operation, job_id, asset_file_id, source_path, dest_path, content_hash, requested_by)
  VALUES ('move_file', j, f, '2020/IMG_1.JPG', '2020/IMG_9.JPG', sha256('a'), u) RETURNING id INTO op;
  PERFORM pg_temp.ok((SELECT batch_id FROM fs_operations WHERE id = op) = mv, 'an operation joins its job''s batch');
  -- Without a job, each operation gets a batch of its own; derived files get none.
  INSERT INTO fs_operations (operation, dest_path, requested_by) VALUES ('create_folder', '2020/Trip', u) RETURNING id INTO cf;
  PERFORM pg_temp.ok((SELECT b2.action FROM fs_operations o JOIN fs_batches b2 ON b2.id = o.batch_id WHERE o.id = cf) = 'create_folder',
    'a folder creation gets a batch');
  INSERT INTO fs_operations (operation, dest_path, content_hash, requested_by)
  VALUES ('create_file', '2020/IMG_1_topaz.JPG', sha256('c'), u) RETURNING id INTO op2;
  PERFORM pg_temp.ok((SELECT batch_id IS NULL FROM fs_operations WHERE id = op2), 'derived files are not undoable');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, dest_path, requested_by, batch_id)
    VALUES ('create_folder', '2020/X', %s, %s)$q$, u, mv), '23514', 'a move batch holds only moves');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, dest_path, requested_by)
    VALUES ('delete_folder', '2020/Trip', %s)$q$, u), '23514', 'folders are deleted only to undo their creation');

  INSERT INTO fs_batches (action, undoes_id, requested_by) VALUES ('undo', mv, u) RETURNING id INTO un;
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, batch_id, undoes_id, asset_file_id, source_path, dest_path, content_hash, requested_by)
    VALUES ('move_file', %s, %s, %s, '2020/IMG_9.JPG', '2020/IMG_1.JPG', %L, %s)$q$, un, op, f, sha256('a'), u),
    '23514', 'only a done operation can be undone');
  UPDATE fs_operations SET status = 'done', finished_at = now() WHERE id IN (op, cf);
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, batch_id, undoes_id, asset_file_id, source_path, dest_path, content_hash, requested_by)
    VALUES ('move_file', %s, %s, %s, '2020/IMG_9.JPG', '2020/IMG_2.JPG', %L, %s)$q$, un, op, f, sha256('a'), u),
    '23514', 'an undo goes back to the exact source');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, batch_id, undoes_id, asset_file_id, source_path, dest_path, content_hash, requested_by)
    VALUES ('move_file', %s, %s, %s, '2020/IMG_9.JPG', '2020/IMG_1.JPG', %L, %s)$q$, un, op, f, sha256('x'), u),
    '23514', 'an undo moves the same content');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, batch_id, undoes_id, dest_path, requested_by)
    VALUES ('delete_folder', %s, %s, '2020/Trip', %s)$q$, un, cf, u),
    '23514', 'an undo batch reverses only operations of the batch it undoes');
  INSERT INTO fs_operations (operation, batch_id, undoes_id, asset_file_id, source_path, dest_path, content_hash, requested_by, status, error_code, finished_at)
  VALUES ('move_file', un, op, f, '2020/IMG_9.JPG', '2020/IMG_1.JPG', sha256('a'), u, 'failed', 'destination_exists', now());
  INSERT INTO fs_operations (operation, batch_id, undoes_id, asset_file_id, source_path, dest_path, content_hash, requested_by)
  VALUES ('move_file', un, op, f, '2020/IMG_9.JPG', '2020/IMG_1.JPG', sha256('a'), u) RETURNING id INTO op2;
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, batch_id, undoes_id, asset_file_id, source_path, dest_path, content_hash, requested_by, status, finished_at)
    VALUES ('move_file', %s, %s, %s, '2020/IMG_9.JPG', '2020/IMG_1.JPG', %L, %s, 'done', now())$q$, un, op, f, sha256('a'), u),
    '23505', 'an operation is undone once; failed attempts do not count');
  PERFORM pg_temp.fails(format($q$INSERT INTO fs_operations (operation, undoes_id, asset_file_id, source_path, dest_path, content_hash, requested_by)
    VALUES ('move_file', %s, %s, '2020/IMG_9.JPG', '2020/IMG_1.JPG', %L, %s)$q$, op, f, sha256('a'), u),
    '23514', 'an undo operation needs its batch');
  -- Undo of a folder creation, and redo of that undo.
  INSERT INTO fs_batches (action, undoes_id, requested_by) VALUES ('undo', (SELECT batch_id FROM fs_operations WHERE id = cf), u) RETURNING id INTO ch;
  INSERT INTO fs_operations (operation, batch_id, undoes_id, dest_path, requested_by, status, finished_at)
  VALUES ('delete_folder', ch, cf, '2020/Trip', u, 'done', now()) RETURNING id INTO op2;
  INSERT INTO fs_batches (action, undoes_id, requested_by) VALUES ('undo', ch, u) RETURNING id INTO ch;
  INSERT INTO fs_operations (operation, batch_id, undoes_id, dest_path, requested_by) VALUES ('create_folder', ch, op2, '2020/Trip', u);
  PERFORM pg_temp.fails(format($q$UPDATE fs_operations SET status = 'failed', error_code = 'oops', finished_at = now() WHERE id = %s$q$, op2),
    '23514', 'known error codes only');
  UPDATE fs_operations SET status = 'failed', error_code = 'folder_not_empty', finished_at = now()
  WHERE batch_id = ch;

  -- ---- Edits: tags
  INSERT INTO tags (name) VALUES ('rule tag') RETURNING id INTO t1;
  INSERT INTO tags (name) VALUES ('new tag') RETURNING id INTO t2;
  INSERT INTO tags (name) VALUES ('confirmed tag') RETURNING id INTO t3;
  INSERT INTO tags (name) VALUES ('later tag') RETURNING id INTO t4;
  INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (a, t1, 'rule', 'auto');
  INSERT INTO asset_tags (asset_id, tag_id, source, status, decided_by, decided_at)
  VALUES (a, t3, 'human', 'confirmed', v, '2020-01-01');
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (u, 'tags.bulk', 'asset') RETURNING id INTO ch;
  PERFORM pg_temp.ok(start_change(ch, 'asset_tags') = ch, 'start_change returns the change id');
  UPDATE asset_tags SET status = 'rejected', decided_by = u, decided_at = '2021-01-01' WHERE asset_id = a AND tag_id IN (t1, t3);
  INSERT INTO asset_tags (asset_id, tag_id, source, status, decided_by, decided_at) VALUES (a, t2, 'human', 'confirmed', u, '2021-01-01');
  INSERT INTO asset_tags (asset_id, tag_id, source, status, decided_by, decided_at) VALUES (b, t2, 'human', 'confirmed', u, '2021-01-01');
  PERFORM pg_temp.ok((SELECT count(*) FROM asset_tag_changes WHERE change_id = ch) = 4, 'every changed row is journalled');
  -- A later change by someone else to one of those rows.
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (v, 'tags.bulk', 'asset') RETURNING id INTO p;
  PERFORM start_change(p, 'asset_tags');
  UPDATE asset_tags SET status = 'rejected', decided_by = v, decided_at = '2022-01-01' WHERE asset_id = b AND tag_id = t2;
  PERFORM set_config('mm.change_id', '', true);
  INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (b, t4, 'rule', 'auto');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM asset_tag_changes WHERE tag_id = t4), 'nothing is journalled outside a change');

  UPDATE changes SET undone_at = now(), undone_by = u WHERE id = ch RETURNING * INTO r;
  PERFORM pg_temp.ok(r.undo_matched = 4 AND r.undo_changed = 3, format('three put back, one changed since (got %s/%s)', r.undo_changed, r.undo_matched));
  PERFORM pg_temp.ok((SELECT source = 'rule' AND status = 'auto' AND decided_by IS NULL FROM asset_tags WHERE asset_id = a AND tag_id = t1),
    'a rejected rule tag is a rule suggestion again');
  PERFORM pg_temp.ok((SELECT status = 'confirmed' AND decided_by = v AND decided_at = '2020-01-01' FROM asset_tags WHERE asset_id = a AND tag_id = t3),
    'a person''s confirmation comes back as theirs');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM asset_tags WHERE asset_id = a AND tag_id = t2), 'an added tag is gone');
  PERFORM pg_temp.ok((SELECT status = 'rejected' AND decided_by = v FROM asset_tags WHERE asset_id = b AND tag_id = t2),
    'a later decision is kept');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM asset_tag_changes WHERE change_id NOT IN (ch, p)), 'the undo is not journalled');
  PERFORM pg_temp.fails(format('UPDATE changes SET undone_at = now() WHERE id = %s', ch), '23001', 'undone only once');
  PERFORM pg_temp.fails(format('UPDATE changes SET undone_at = NULL, undone_by = NULL, undo_matched = NULL, undo_changed = NULL WHERE id = %s', ch),
    '23001', 'an undo cannot be taken back');
  PERFORM pg_temp.fails(format('UPDATE asset_tags SET status = ''rejected'' WHERE asset_id = %s AND tag_id = %s', a, t3),
    '23001', 'restored decisions are protected again');

  -- ---- Edits: set items
  INSERT INTO sets (owner_id, name) VALUES (v, 'Trip') RETURNING id INTO s;
  INSERT INTO set_items (set_id, asset_id, position, added_by) VALUES (s, a, 1, v);
  INSERT INTO audit_log (user_id, action, entity_type, entity_id) VALUES (v, 'sets.items', 'set', s) RETURNING id INTO ch;
  PERFORM start_change(ch, 'set_items', s);
  INSERT INTO set_items (set_id, asset_id, position, added_by) VALUES (s, b, 0, v);
  UPDATE set_items SET position = 5 WHERE set_id = s AND asset_id = a;
  UPDATE set_items SET position = 2 WHERE set_id = s AND asset_id = a;
  PERFORM pg_temp.ok((SELECT (before ->> 'position')::int = 1 AND (after ->> 'position')::int = 2
    FROM set_item_changes WHERE change_id = ch AND asset_id = a), 'first before, last after');
  PERFORM set_config('mm.change_id', '', true);
  UPDATE changes SET undone_at = now(), undone_by = v WHERE id = ch RETURNING * INTO r;
  PERFORM pg_temp.ok(r.undo_changed = 2 AND (SELECT array_agg(asset_id) FROM set_items WHERE set_id = s) = ARRAY[a]
    AND (SELECT position FROM set_items WHERE set_id = s AND asset_id = a) = 1, 'set items as before');
  INSERT INTO audit_log (user_id, action, entity_type, entity_id) VALUES (v, 'sets.items', 'set', s) RETURNING id INTO ch;
  PERFORM start_change(ch, 'set_items', s);
  DELETE FROM set_items WHERE set_id = s;
  PERFORM set_config('mm.change_id', '', true);
  UPDATE changes SET undone_at = now(), undone_by = v WHERE id = ch;
  PERFORM pg_temp.ok((SELECT position = 1 AND added_by = v FROM set_items WHERE set_id = s AND asset_id = a), 'a removed photo comes back in place');

  -- ---- Edits: deleting a set or a saved view
  INSERT INTO saved_views (owner_id, name, filter) VALUES (v, 'Summer', '{}') RETURNING id INTO sv;
  INSERT INTO audit_log (user_id, action, entity_type, entity_id) VALUES (v, 'sets.delete', 'set', s) RETURNING id INTO ch;
  PERFORM start_change(ch, 'set_delete', s);
  UPDATE sets SET deleted_at = now(), deleted_by = v WHERE id = s;
  PERFORM pg_temp.fails(format('UPDATE saved_views SET deleted_at = now() WHERE id = %s', sv), '23514', 'deleted_at and deleted_by go together');
  PERFORM set_config('mm.change_id', '', true);
  UPDATE changes SET undone_at = now(), undone_by = v WHERE id = ch RETURNING * INTO r;
  PERFORM pg_temp.ok(r.undo_changed = 1 AND (SELECT deleted_at IS NULL FROM sets WHERE id = s)
    AND EXISTS (SELECT 1 FROM set_items WHERE set_id = s), 'a deleted set comes back with its photos');
  INSERT INTO audit_log (user_id, action, entity_type, entity_id) VALUES (v, 'views.delete', 'saved_view', sv) RETURNING id INTO ch;
  PERFORM start_change(ch, 'saved_view_delete', sv);
  UPDATE saved_views SET deleted_at = now(), deleted_by = v WHERE id = sv;
  UPDATE changes SET undone_at = now(), undone_by = v WHERE id = ch;
  PERFORM pg_temp.ok((SELECT deleted_at IS NULL FROM saved_views WHERE id = sv), 'a deleted view comes back');
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (v, 'test', 'set') RETURNING id INTO p;
  PERFORM pg_temp.fails(format($q$INSERT INTO changes (id, user_id, kind) VALUES (%s, %s, 'set_delete')$q$, p, v),
    '23514', 'set and view changes name their entity');

  -- ---- Edits: bulk location
  INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (a, 'exif_gps', 10, 20, 'auto');
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (v, 'places.bulk', 'asset') RETURNING id INTO ch;
  PERFORM start_change(ch, 'bulk_location');
  UPDATE asset_locations SET status = 'rejected', decided_by = v, decided_at = now(), batch_id = ch
  WHERE asset_id = a AND source = 'exif_gps';
  INSERT INTO asset_locations (asset_id, source, lat, lon, status, decided_by, decided_at, batch_id)
  VALUES (a, 'human', 30, 40, 'confirmed', v, now(), ch);
  PERFORM pg_temp.ok((SELECT lat FROM assets WHERE id = a) = 30, 'the bulk location took effect');
  UPDATE changes SET undone_at = now(), undone_by = v WHERE id = ch RETURNING * INTO r;
  PERFORM pg_temp.ok(r.undo_matched = 2 AND r.undo_changed = 2 AND (SELECT lat FROM assets WHERE id = a) = 10,
    'after undo the GPS position counts again');
END $$;
ROLLBACK;
