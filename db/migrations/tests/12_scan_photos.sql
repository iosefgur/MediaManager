\ir helpers.sql
BEGIN;
DO $$
DECLARE old_run bigint; run bigint; done_run bigint; a_new bigint; a_changed bigint; a_dup bigint;
BEGIN
  -- A scan from before 0015 is marked as not recording photos; new scans record them.
  INSERT INTO scan_runs (status, finished_at, photos_recorded) VALUES ('completed', now(), false) RETURNING id INTO old_run;
  INSERT INTO scan_runs DEFAULT VALUES RETURNING id INTO run;
  PERFORM pg_temp.ok((SELECT photos_recorded FROM scan_runs WHERE id = run), 'new scans record photos');

  a_new := pg_temp.new_asset('scan photo new');
  INSERT INTO scan_assets VALUES (run, a_new, 'added');
  a_changed := pg_temp.new_asset('scan photo changed', NULL, a_new);
  INSERT INTO scan_assets VALUES (run, a_changed, 'changed');
  PERFORM pg_temp.ok((SELECT count(*) = 2 FROM scan_assets WHERE scan_run_id = run), 'added and changed are recorded');

  -- The first kind of a photo wins; a second row for the same photo is refused or ignored.
  PERFORM pg_temp.fails(format('INSERT INTO scan_assets VALUES (%s, %s, %L)', run, a_new, 'added'), '23505', 'one row per photo and scan');
  INSERT INTO scan_assets VALUES (run, a_new, 'added') ON CONFLICT DO NOTHING;
  PERFORM pg_temp.ok((SELECT count(*) = 1 FROM scan_assets WHERE asset_id = a_new), 'ON CONFLICT DO NOTHING keeps the first');

  -- The kind must match replaces_id; only known kinds.
  a_dup := pg_temp.new_asset('scan photo plain');
  PERFORM pg_temp.fails(format('INSERT INTO scan_assets VALUES (%s, %s, %L)', run, a_dup, 'changed'), '23514', 'changed needs replaces_id');
  PERFORM pg_temp.fails(format('INSERT INTO scan_assets VALUES (%s, %s, %L)', run, a_changed, 'added'), '23514', 'added needs no replaces_id');
  PERFORM pg_temp.fails(format('INSERT INTO scan_assets VALUES (%s, %s, %L)', run, a_dup, 'moved'), '23514', 'unknown kind');

  -- Rows are facts.
  PERFORM pg_temp.fails(format('UPDATE scan_assets SET kind = %L WHERE asset_id = %s', 'changed', a_new), '23001', 'rows cannot be changed');

  -- A photo created before the scan started is not the scan's.
  UPDATE scan_runs SET started_at = now() + interval '1 minute' WHERE id = run;
  PERFORM pg_temp.fails(format('INSERT INTO scan_assets VALUES (%s, %s, %L)', run, a_dup, 'added'), '23514', 'photo older than the scan');
  UPDATE scan_runs SET started_at = now() WHERE id = run;

  -- Only a running scan that records photos may record.
  PERFORM pg_temp.fails(format('INSERT INTO scan_assets VALUES (%s, %s, %L)', old_run, a_dup, 'added'), '23514', 'an old scan records nothing');
  UPDATE scan_runs SET status = 'completed', finished_at = now() WHERE id = run;
  PERFORM pg_temp.fails(format('INSERT INTO scan_assets VALUES (%s, %s, %L)', run, a_dup, 'added'), '23514', 'a finished scan records nothing');
  PERFORM pg_temp.ok((SELECT count(*) = 2 FROM scan_assets WHERE scan_run_id = run), 'its rows stay after it finished');
  done_run := run;

  -- Rows go with their scan, and the index serves the per-photo probe of found_by_scans.
  PERFORM pg_temp.ok(EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'scan_assets_asset'), 'per-photo index');
  DELETE FROM scan_runs WHERE id = done_run;
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM scan_assets WHERE scan_run_id = done_run), 'rows cascade with the scan');
END $$;
ROLLBACK;
