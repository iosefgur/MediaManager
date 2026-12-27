\ir helpers.sql
-- People in videos and a place from nearby photos (0020): the rows and their guards, the rule
-- (borrow_from_photos), the queueing triggers, undo, merging, deleting a person, carrying decisions
-- forward. All names, places and times are invented.
CREATE FUNCTION pg_temp.new_video(p_seed text) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
  VALUES ('video', sha256(p_seed::bytea), 50000000, 'video/mp4') RETURNING id
$$;
-- A date from the file (second precision) or, with another precision, from the folder name.
CREATE FUNCTION pg_temp.dated(p_asset bigint, p_at timestamp, p_precision text DEFAULT 'second') RETURNS void
LANGUAGE sql AS $$
  INSERT INTO asset_dates (asset_id, source, taken_at, precision)
  SELECT p_asset, CASE WHEN p_precision IN ('minute', 'second')
                       THEN CASE a.asset_type WHEN 'video' THEN 'video_tags' ELSE 'exif' END
                       ELSE 'folder' END, p_at, p_precision
  FROM assets a WHERE a.id = p_asset
$$;
CREATE FUNCTION pg_temp.gps(p_asset bigint, p_lat float8, p_lon float8) RETURNS void LANGUAGE sql AS $$
  INSERT INTO asset_locations (asset_id, source, lat, lon, status)
  SELECT p_asset, CASE a.asset_type WHEN 'video' THEN 'video_gps' ELSE 'exif_gps' END, p_lat, p_lon, 'auto'
  FROM assets a WHERE a.id = p_asset
$$;
CREATE FUNCTION pg_temp.face(p_asset bigint, p_model bigint, p_person bigint, p_user bigint) RETURNS bigint
LANGUAGE sql AS $$
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, person_id, person_status,
                     decided_by, decided_at)
  VALUES (p_asset, p_model, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1), p_person, 'confirmed', p_user, now())
  RETURNING id
$$;
CREATE FUNCTION pg_temp.person(p_name text, p_user bigint) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO persons (name, created_by) VALUES (p_name, p_user) RETURNING id
$$;
CREATE FUNCTION pg_temp.queued() RETURNS bigint[] LANGUAGE sql AS $$
  SELECT coalesce(array_agg(asset_id ORDER BY asset_id), '{}') FROM jobs
  WHERE job_type = 'borrow_from_photos' AND status = 'queued'
$$;
CREATE FUNCTION pg_temp.vp(p_asset bigint, p_person bigint) RETURNS video_people LANGUAGE sql AS $$
  SELECT * FROM video_people WHERE asset_id = p_asset AND person_id = p_person
$$;

BEGIN;
DO $$
DECLARE u bigint; mf bigint; orla bigint; bram bigint; cass bigint; dana bigint;
        fh bigint; fo bigint; fq bigint; fl bigint;
        q1 bigint; q2 bigint; q3 bigint; q4 bigint; q5 bigint; r1 bigint; r2 bigint;
        w1 bigint; w2 bigint; w3 bigint; w4 bigint; w5 bigint; w6 bigint; w7 bigint; w8 bigint; w9 bigint;
        bram_q2 bigint; ch bigint; r record; n integer; a record;
BEGIN
  u := pg_temp.new_user('member1');
  mf := pg_temp.new_model('face', 'v1');
  orla := pg_temp.person('Orla', u); bram := pg_temp.person('Bram', u);
  cass := pg_temp.person('Cass', u); dana := pg_temp.person('Dana', u);
  fh := pg_temp.new_folder('', 'harbour');
  fo := pg_temp.new_folder('harbour', '[Originals]');
  fq := pg_temp.new_folder('', 'quay');
  fl := pg_temp.new_folder('', 'lantern');

  -- Photos. harbour: q1 14:00 Orla, q2 14:10 Orla and Bram, both with GPS about 240 m apart;
  -- q3 a hidden [Originals] copy at 14:20 with Cass; q4 dated by its folder only, with Dana.
  -- lantern: r1 09:00 Orla and r2 09:05, about 5.5 km apart.
  q1 := pg_temp.new_asset('q1'); PERFORM pg_temp.new_file(q1, fh, 'q1.jpg');
  q2 := pg_temp.new_asset('q2'); PERFORM pg_temp.new_file(q2, fh, 'q2.jpg');
  q3 := pg_temp.new_asset('q3'); PERFORM pg_temp.new_file(q3, fo, 'q3.jpg');
  q4 := pg_temp.new_asset('q4'); PERFORM pg_temp.new_file(q4, fh, 'q4.jpg');
  r1 := pg_temp.new_asset('r1'); PERFORM pg_temp.new_file(r1, fl, 'r1.jpg');
  r2 := pg_temp.new_asset('r2'); PERFORM pg_temp.new_file(r2, fl, 'r2.jpg');
  PERFORM pg_temp.dated(q1, '2022-05-07 14:00:00'); PERFORM pg_temp.gps(q1, 32.80000, 34.98000);
  PERFORM pg_temp.dated(q2, '2022-05-07 14:10:00'); PERFORM pg_temp.gps(q2, 32.80200, 34.98100);
  PERFORM pg_temp.dated(q3, '2022-05-07 14:20:00'); PERFORM pg_temp.gps(q3, 10.0, 10.0);
  PERFORM pg_temp.dated(q4, '2022-05-07', 'day');
  PERFORM pg_temp.dated(r1, '2022-05-08 09:00:00'); PERFORM pg_temp.gps(r1, 32.00, 35.00);
  PERFORM pg_temp.dated(r2, '2022-05-08 09:05:00'); PERFORM pg_temp.gps(r2, 32.05, 35.00);
  PERFORM pg_temp.face(q1, mf, orla, u);
  PERFORM pg_temp.face(q2, mf, orla, u);
  bram_q2 := pg_temp.face(q2, mf, bram, u);
  PERFORM pg_temp.face(q3, mf, cass, u);
  PERFORM pg_temp.face(q4, mf, dana, u);
  PERFORM pg_temp.face(r1, mf, orla, u);

  -- Videos.
  w1 := pg_temp.new_video('w1'); PERFORM pg_temp.new_file(w1, fh, 'w1.mp4');   -- 14:20
  w2 := pg_temp.new_video('w2'); PERFORM pg_temp.new_file(w2, fh, 'w2.mp4');   -- 14:40:01, just too late
  w3 := pg_temp.new_video('w3'); PERFORM pg_temp.new_file(w3, fh, 'w3.mp4');   -- 14:40:00, exactly 30 min after q2
  w4 := pg_temp.new_video('w4'); PERFORM pg_temp.new_file(w4, fq, 'w4.mp4');   -- 14:05 in another folder
  w5 := pg_temp.new_video('w5'); PERFORM pg_temp.new_file(w5, fh, 'w5.mp4');   -- dated by its folder only
  w6 := pg_temp.new_video('w6'); PERFORM pg_temp.new_file(w6, fl, 'w6.mp4');   -- lantern 09:10
  w7 := pg_temp.new_video('w7'); PERFORM pg_temp.new_file(w7, fh, 'w7.mp4');   -- 14:15 with its own GPS
  w8 := pg_temp.new_video('w8'); PERFORM pg_temp.new_file(w8, fo, 'w8.mp4');   -- hidden, 14:20
  w9 := pg_temp.new_video('w9'); PERFORM pg_temp.new_file(w9, fh, 'w9.mp4');   -- 00:10, near q4's midnight
  PERFORM pg_temp.dated(w1, '2022-05-07 14:20:00');
  PERFORM pg_temp.dated(w2, '2022-05-07 14:40:01');
  PERFORM pg_temp.dated(w3, '2022-05-07 14:40:00');
  PERFORM pg_temp.dated(w4, '2022-05-07 14:05:00');
  PERFORM pg_temp.dated(w5, '2022-05-07', 'day');
  PERFORM pg_temp.dated(w6, '2022-05-08 09:10:00');
  PERFORM pg_temp.dated(w7, '2022-05-07 14:15:00'); PERFORM pg_temp.gps(w7, 40.0, -3.7);
  PERFORM pg_temp.dated(w8, '2022-05-07 14:20:00');
  PERFORM pg_temp.dated(w9, '2022-05-07 00:10:00', 'minute');

  -- A video's date queues it when it has nearby photos with people or places.
  PERFORM pg_temp.ok(pg_temp.queued() = (SELECT array_agg(x ORDER BY x) FROM unnest(ARRAY[w1, w3, w6, w7]) x),
    'importing dated videos queues those with nearby photos that tell something');
  DELETE FROM jobs;

  -- ---- The rule
  SELECT count(*) FILTER (WHERE aspect = 'people') AS people, count(*) FILTER (WHERE aspect = 'location') AS places
  INTO r FROM borrow_from_photos();
  PERFORM pg_temp.ok(r.people = 7, format('seven people rows are added (%s)', r.people));
  PERFORM pg_temp.ok(r.places = 3, format('three places are borrowed: w1, w3, w7 (%s)', r.places));
  PERFORM pg_temp.ok((SELECT count(*) FROM video_people) = 7 AND NOT EXISTS (SELECT 1 FROM video_people WHERE status <> 'probable'),
    'all of them are guesses');
  PERFORM pg_temp.ok((pg_temp.vp(w1, orla)).photo_count = 2 AND (pg_temp.vp(w1, orla)).evidence_asset_ids = ARRAY[q2, q1]
                     AND (pg_temp.vp(w1, orla)).source = 'same_folder_photos',
    'Orla in w1 from two photos, the closest in time first');
  PERFORM pg_temp.ok((pg_temp.vp(w1, bram)).photo_count = 1 AND (pg_temp.vp(w1, bram)).evidence_asset_ids = ARRAY[q2], 'Bram in w1');
  PERFORM pg_temp.ok((pg_temp.vp(w3, orla)).status IS NOT NULL AND (pg_temp.vp(w3, bram)).status IS NOT NULL
                     AND (pg_temp.vp(w3, orla)).evidence_asset_ids = ARRAY[q2], '30 minutes exactly still counts');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM video_people WHERE asset_id IN (w2, w4, w5, w8, w9)),
    'nothing for: 30 min and 1 s, another folder, a date without time, a hidden video, a photo without time');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM video_people WHERE person_id IN (cass, dana)),
    'hidden photos and photos without a time of day tell nothing');
  PERFORM pg_temp.ok((pg_temp.vp(w6, orla)).status IS NOT NULL AND (pg_temp.vp(w7, orla)).status IS NOT NULL AND (pg_temp.vp(w7, bram)).status IS NOT NULL,
    'w6 and w7 get their people');
  SELECT * INTO a FROM assets WHERE id = w1;
  PERFORM pg_temp.ok(a.location_source = 'same_folder_photos' AND a.location_is_approximate
                     AND a.lat = 32.801 AND a.lon = 34.9805 AND a.place_id IS NULL,
    format('w1 borrows the middle of q1 and q2, approximate (%s, %s)', a.lat, a.lon));
  PERFORM pg_temp.ok((SELECT evidence FROM asset_locations WHERE asset_id = w1 AND source = 'same_folder_photos')
                     = jsonb_build_object('asset_ids', jsonb_build_array(q2, q1)), 'with q2 and q1 as evidence, closest first');
  PERFORM pg_temp.ok((SELECT lat = 32.802 AND lon = 34.981 AND location_is_approximate FROM assets WHERE id = w3), 'w3 borrows q2 alone');
  PERFORM pg_temp.ok((SELECT lat IS NULL AND location_source IS NULL FROM assets WHERE id = w6),
    'photos 5.5 km apart disagree: no place for w6');
  PERFORM pg_temp.ok((SELECT location_source = 'video_gps' AND lat = 40.0 AND NOT location_is_approximate FROM assets WHERE id = w7),
    'a video''s own GPS wins over the borrowed place');
  PERFORM pg_temp.ok(EXISTS (SELECT 1 FROM asset_locations WHERE asset_id = w7 AND source = 'same_folder_photos' AND status = 'auto'),
    'the borrowed claim waits underneath');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM borrow_from_photos()), 'a second run changes nothing');

  -- One place for all nearby photos: the place alone.
  INSERT INTO places (kind, name, lat, lon, created_by) VALUES ('custom', 'Synthetic Bay', 32.5, 35.5, u) RETURNING id INTO n;
  INSERT INTO asset_locations (asset_id, source, place_id, status, decided_by, decided_at)
  VALUES (r1, 'human', n, 'confirmed', u, now()), (r2, 'human', n, 'confirmed', u, now());
  PERFORM pg_temp.ok(pg_temp.queued() = ARRAY[w6], 'a photo''s new place queues the videos near it');
  PERFORM pg_temp.ok((SELECT array_agg(aspect) FROM borrow_from_photos(ARRAY[w6])) = ARRAY['location'], 'w6 changes its place only');
  PERFORM pg_temp.ok((SELECT place_id = n AND lat = 32.5 AND location_is_approximate AND location_source = 'same_folder_photos'
                      FROM assets WHERE id = w6), 'w6 takes the place both photos share');
  DELETE FROM jobs;

  -- ---- Guards
  PERFORM pg_temp.fails(format($q$INSERT INTO video_people (asset_id, person_id, source, status, decided_by, decided_at)
    VALUES (%s, %s, 'human', 'confirmed', %s, now())$q$, q1, orla, u), '23514', 'people from nearby photos only on videos');
  PERFORM pg_temp.fails(format($q$INSERT INTO video_people (asset_id, person_id, source, status, photo_count, decided_by, decided_at)
    VALUES (%s, %s, 'same_folder_photos', 'probable', 1, %s, now())$q$, w4, orla, u), '23514', 'a guess has no decider');
  PERFORM pg_temp.fails(format($q$INSERT INTO video_people (asset_id, person_id, source, status)
    VALUES (%s, %s, 'same_folder_photos', 'confirmed')$q$, w4, orla), '23514', 'a decision has a decider');
  PERFORM pg_temp.fails(format($q$INSERT INTO video_people (asset_id, person_id, source, status, photo_count)
    VALUES (%s, %s, 'human', 'probable', 1)$q$, w4, orla), '23514', 'a person added by hand is no guess');
  PERFORM pg_temp.fails(format($q$INSERT INTO video_people (asset_id, person_id, source, status, photo_count)
    VALUES (%s, %s, 'same_folder_photos', 'probable', 0)$q$, w4, orla), '23514', 'a guess comes from a photo');
  PERFORM pg_temp.fails(format($q$INSERT INTO video_people (asset_id, person_id, source, status, photo_count, evidence_asset_ids)
    VALUES (%s, %s, 'same_folder_photos', 'probable', 11, (SELECT array_agg(i::bigint) FROM generate_series(1, 11) i))$q$, w4, orla),
    '23514', 'at most 10 photos of evidence');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, lat, lon, status)
    VALUES (%s, 'same_folder_photos', 1, 1, 'auto')$q$, q1), '23514', 'only videos borrow a place');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, lat, lon, status)
    VALUES (%s, 'same_folder_photos', 1, 1, 'auto')$q$, w1), '23505', 'one borrowed place per video');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, lat, lon, status)
    VALUES (%s, 'same_folder_photos', 1, 1, 'suggested')$q$, w2), '23514', 'a borrowed place is automatic, never a suggestion');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('borrow_from_photos', 'asset:%s', %s)$q$, q1, q1), '23514', 'no job for a photo');
  PERFORM pg_temp.fails($q$SELECT enqueue_job('borrow_from_photos', 'asset:1')$q$, '23514', 'a job for one video names it');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('borrow_from_photos', 'video:%s', %s)$q$, w1, w1), '23514', 'keys are asset:<id>');
  PERFORM pg_temp.ok(enqueue_job('borrow_from_photos', 'library') IS NOT NULL, 'or library, for every video');
  DELETE FROM jobs;

  -- ---- Decisions, journalled for undo
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (u, 'video_people.bulk', 'asset') RETURNING id INTO ch;
  PERFORM start_change(ch, 'video_people');
  UPDATE video_people SET status = 'removed', decided_by = u, decided_at = clock_timestamp()
  WHERE asset_id = w1 AND person_id = orla;
  UPDATE video_people SET status = 'confirmed', decided_by = u, decided_at = clock_timestamp()
  WHERE asset_id = w3 AND person_id = bram;
  INSERT INTO video_people (asset_id, person_id, source, status, decided_by, decided_at)
  VALUES (w4, cass, 'human', 'confirmed', u, clock_timestamp());
  PERFORM set_config('mm.change_id', '', true);
  PERFORM pg_temp.ok((SELECT count(*) FROM video_person_changes WHERE change_id = ch) = 3, 'three rows journalled');
  PERFORM pg_temp.fails(format($q$UPDATE video_people SET status = 'probable', decided_by = NULL
    WHERE asset_id = %s AND person_id = %s$q$, w3, bram), '23001', 'a decision is not overwritten');
  PERFORM pg_temp.fails(format('DELETE FROM video_people WHERE asset_id = %s AND person_id = %s', w1, orla), '23001',
    'nor deleted');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM borrow_from_photos()), 'the rule keeps every decision');
  PERFORM pg_temp.ok((pg_temp.vp(w1, orla)).status = 'removed', 'a removal is remembered');

  -- Bram is no longer named on q2: the videos near it are queued, and the rule drops only guesses.
  UPDATE faces SET person_id = NULL, person_status = 'none', decided_by = NULL, decided_at = NULL WHERE id = bram_q2;
  PERFORM pg_temp.ok(pg_temp.queued() = (SELECT array_agg(x ORDER BY x) FROM unnest(ARRAY[w1, w3, w7]) x),
    format('a face no longer confirmed queues the videos near its photo (%s)', pg_temp.queued()));
  PERFORM borrow_from_photos(pg_temp.queued());
  PERFORM pg_temp.ok((pg_temp.vp(w1, bram)).status IS NULL AND (pg_temp.vp(w7, bram)).status IS NULL, 'the guesses of Bram go');
  PERFORM pg_temp.ok((pg_temp.vp(w3, bram)).status = 'confirmed', 'the confirmation stays');
  DELETE FROM jobs;

  -- Undo puts back exactly what the change did, and queues those videos for the rule.
  UPDATE changes SET undone_at = now(), undone_by = u WHERE id = ch RETURNING undo_matched, undo_changed INTO r;
  PERFORM pg_temp.ok(r.undo_matched = 3 AND r.undo_changed = 3, format('three rows put back (%s, %s)', r.undo_matched, r.undo_changed));
  PERFORM pg_temp.ok((pg_temp.vp(w1, orla)).status = 'probable' AND (pg_temp.vp(w1, orla)).decided_by IS NULL
                     AND (pg_temp.vp(w1, orla)).evidence_asset_ids = ARRAY[q2, q1], 'Orla in w1 is a guess again');
  PERFORM pg_temp.ok((pg_temp.vp(w3, bram)).status = 'probable', 'Bram in w3 is a guess again');
  PERFORM pg_temp.ok((pg_temp.vp(w4, cass)).status IS NULL, 'Cass added by hand is gone');
  PERFORM pg_temp.ok(pg_temp.queued() = (SELECT array_agg(x ORDER BY x) FROM unnest(ARRAY[w1, w3, w4]) x), 'the videos are queued');
  PERFORM borrow_from_photos(pg_temp.queued());
  PERFORM pg_temp.ok((pg_temp.vp(w3, bram)).status IS NULL, 'and the out-of-date guess goes');
  DELETE FROM jobs;

  -- ---- Places: a person's word wins
  UPDATE asset_locations SET status = 'rejected', decided_by = u, decided_at = clock_timestamp()
  WHERE asset_id = w1 AND source = 'same_folder_photos';
  PERFORM pg_temp.ok((SELECT lat IS NULL FROM assets WHERE id = w1), 'a rejected borrowed place is no place');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM borrow_from_photos(ARRAY[w1])), 'and the rule leaves the rejection alone');
  -- A bulk "unknown" rejects a borrowed place too, and its undo gives it back.
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (u, 'locations.bulk', 'asset') RETURNING id INTO ch;
  PERFORM start_change(ch, 'bulk_location');
  UPDATE asset_locations SET status = 'rejected', decided_by = u, decided_at = clock_timestamp(), batch_id = ch
  WHERE asset_id = w6 AND source = 'same_folder_photos';
  PERFORM set_config('mm.change_id', '', true);
  PERFORM pg_temp.ok((SELECT lat IS NULL FROM assets WHERE id = w6), 'w6 has no place after the bulk change');
  UPDATE changes SET undone_at = now(), undone_by = u WHERE id = ch RETURNING undo_matched, undo_changed INTO r;
  PERFORM pg_temp.ok(r.undo_changed = 1 AND (SELECT location_source = 'same_folder_photos' FROM assets WHERE id = w6),
    'undoing it gives the borrowed place back');
  INSERT INTO asset_locations (asset_id, source, lat, lon, status, decided_by, decided_at)
  VALUES (w3, 'human', 31.0, 34.0, 'confirmed', u, now());
  PERFORM pg_temp.ok((SELECT location_source = 'human' AND lat = 31.0 FROM assets WHERE id = w3), 'a person''s place wins');

  -- ---- Queueing
  -- q1 moves to 13:00 (a person's date): videos it was near (w1, w7) are queued; it is near none now.
  INSERT INTO asset_dates (asset_id, source, taken_at, precision, status, decided_by, decided_at)
  VALUES (q1, 'human', '2022-05-07 13:00:00', 'second', 'confirmed', u, now());
  PERFORM pg_temp.ok(pg_temp.queued() = (SELECT array_agg(x ORDER BY x) FROM unnest(ARRAY[w1, w7]) x),
    format('a photo''s new date queues the videos near its old and new time (%s)', pg_temp.queued()));
  DELETE FROM jobs;
  -- w2 moves to 14:25: near q2 now.
  INSERT INTO asset_dates (asset_id, source, taken_at, precision, status, decided_by, decided_at)
  VALUES (w2, 'human', '2022-05-07 14:25:00', 'second', 'confirmed', u, now());
  PERFORM pg_temp.ok(pg_temp.queued() = ARRAY[w2], 'a video''s new date queues it');
  DELETE FROM jobs;
  -- A photo with neither a place nor a confirmed face queues nothing.
  q5 := pg_temp.new_asset('q5'); PERFORM pg_temp.new_file(q5, fh, 'q5.jpg');
  PERFORM pg_temp.dated(q5, '2022-05-07 14:20:00');
  PERFORM pg_temp.ok(pg_temp.queued() = '{}', 'a photo that tells nothing queues nothing');

  -- ---- Merging people
  DECLARE e1 bigint; e2 bigint; g1 bigint; g2 bigint; w6b bigint;
  BEGIN
    e1 := pg_temp.person('Eve', u); e2 := pg_temp.person('Eve L', u);
    g1 := pg_temp.person('Gil', u); g2 := pg_temp.person('Gil K', u);
    INSERT INTO video_people (asset_id, person_id, source, status, photo_count, decided_by, decided_at) VALUES
      (w6, e1, 'human', 'removed', 0, u, now()), (w6, e2, 'human', 'confirmed', 0, u, now()),
      (w4, e1, 'same_folder_photos', 'probable', 1, NULL, NULL),
      (w2, e1, 'human', 'confirmed', 0, u, now()),
      (w9, g1, 'human', 'confirmed', 0, u, now()), (w9, g2, 'human', 'removed', 0, u, now());
    PERFORM pg_temp.face(q2, mf, e1, u);
    DELETE FROM jobs;
    PERFORM merge_persons(e1, e2);
    PERFORM merge_persons(g1, g2);
    PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM video_people WHERE person_id IN (e1, g1)), 'merged people keep no rows');
    PERFORM pg_temp.ok((pg_temp.vp(w6, e2)).status = 'confirmed', 'the surviving person''s stronger decision stays');
    PERFORM pg_temp.ok((pg_temp.vp(w4, e2)).status = 'probable' AND (pg_temp.vp(w2, e2)).status = 'confirmed', 'other rows move');
    PERFORM pg_temp.ok((pg_temp.vp(w9, g2)).status = 'confirmed' AND (pg_temp.vp(w9, g2)).decided_by = u,
      'a confirmation wins over a removal, whoever held it');
    PERFORM pg_temp.ok(pg_temp.queued() = '{}', 'a merge queues no video');
    PERFORM pg_temp.ok((SELECT person_id FROM faces WHERE asset_id = q2 AND person_status = 'confirmed' ORDER BY id DESC LIMIT 1) = e2,
      'faces still move');
    PERFORM pg_temp.fails(format($q$INSERT INTO video_people (asset_id, person_id, source, status, decided_by, decided_at)
      VALUES (%s, %s, 'human', 'confirmed', %s, now())$q$, w5, e1, u), '23514', 'never a merged person');

    -- ---- Deleting a person: removals go with them, a confirmation stops it
    g1 := pg_temp.person('Hal', u); g2 := pg_temp.person('Ivy', u);
    INSERT INTO video_people (asset_id, person_id, source, status, decided_by, decided_at)
    VALUES (w5, g1, 'human', 'removed', u, now()), (w5, g2, 'human', 'confirmed', u, now());
    DELETE FROM persons WHERE id = g1;
    PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM video_people WHERE person_id = g1), 'a removal goes with its person');
    PERFORM pg_temp.fails(format('DELETE FROM persons WHERE id = %s', g2), '23001', 'a person confirmed in a video stays');

    -- ---- A new video at the same path keeps the decisions, not the guesses
    INSERT INTO assets (asset_type, content_hash, byte_size, mime_type, replaces_id)
    VALUES ('video', sha256('w6b'::bytea), 50000000, 'video/mp4', w6) RETURNING id INTO w6b;
    PERFORM carry_forward_user_data(w6, w6b);
    PERFORM pg_temp.ok((SELECT array_agg(person_id) FROM video_people WHERE asset_id = w6b) = ARRAY[e2],
      'only the decided rows are carried forward');
  END;

  PERFORM pg_temp.ok((SELECT count(*) FROM pg_indexes WHERE indexname = 'video_people_person') = 1, 'the People list has its index');
END $$;
ROLLBACK;
