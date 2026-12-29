\ir helpers.sql
-- Faces in videos (0022): faces with their time in the video, never in a group; the people of a video
-- from its confirmed faces (replacing a guess, kept while a face is confirmed, gone with the last
-- one); removals bar suggestions; merging; group suggestions see only photo faces; the two new jobs.
-- All names, places and times are invented.
CREATE FUNCTION pg_temp.new_video(p_seed text) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
  VALUES ('video', sha256(p_seed::bytea), 50000000, 'video/mp4') RETURNING id
$$;
CREATE FUNCTION pg_temp.vface(p_video bigint, p_model bigint, p_ms integer, p_track integer,
                              p_embedding vector DEFAULT NULL) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, video_ms, video_track)
  VALUES (p_video, p_model, 0.3, 0.2, 0.1, 0.15, 0.8, coalesce(p_embedding, pg_temp.axis(512, 1)), p_ms, p_track)
  RETURNING id
$$;
CREATE FUNCTION pg_temp.confirm(p_face bigint, p_person bigint, p_user bigint) RETURNS void LANGUAGE sql AS $$
  UPDATE faces SET person_id = p_person, person_status = 'confirmed', match_score = NULL,
                   decided_by = p_user, decided_at = clock_timestamp() WHERE id = p_face
$$;
CREATE FUNCTION pg_temp.clear(p_face bigint) RETURNS void LANGUAGE sql AS $$
  UPDATE faces SET person_id = NULL, person_status = 'none', decided_by = NULL, decided_at = NULL WHERE id = p_face
$$;
CREATE FUNCTION pg_temp.vp(p_asset bigint, p_person bigint) RETURNS video_people LANGUAGE sql AS $$
  SELECT * FROM video_people WHERE asset_id = p_asset AND person_id = p_person
$$;
CREATE FUNCTION pg_temp.queued(p_type text) RETURNS bigint[] LANGUAGE sql AS $$
  SELECT coalesce(array_agg(asset_id ORDER BY asset_id), '{}') FROM jobs WHERE job_type = p_type AND status = 'queued'
$$;
CREATE FUNCTION pg_temp.near(p_axis integer, p_cos real, p_other integer) RETURNS vector LANGUAGE sql AS $$
  SELECT array_agg(CASE i WHEN p_axis THEN p_cos WHEN p_other THEN sqrt(1 - p_cos * p_cos) ELSE 0 END ORDER BY i)::real[]::vector
  FROM generate_series(1, 512) i
$$;

BEGIN;
DO $$
DECLARE u bigint; mf bigint; fp bigint; orla bigint; bram bigint; cass bigint; dana bigint; eli bigint;
        p1 bigint; p2 bigint; v1 bigint; v2 bigint; v3 bigint; v4 bigint;
        f1 bigint; f2 bigint; f3 bigint; f4 bigint; f5 bigint; f6 bigint; g1 bigint; g2 bigint; c1 bigint;
        ch bigint; t timestamptz; r record; rev integer;
BEGIN
  u := pg_temp.new_user('member1');
  mf := use_ai_model('face', 'local', 'synthetic-face', 'v1');
  INSERT INTO persons (name, created_by) VALUES ('Orla', u) RETURNING id INTO orla;
  INSERT INTO persons (name, created_by) VALUES ('Bram', u) RETURNING id INTO bram;
  INSERT INTO persons (name, created_by) VALUES ('Cass', u) RETURNING id INTO cass;
  INSERT INTO persons (name, created_by) VALUES ('Dana', u) RETURNING id INTO dana;
  INSERT INTO persons (name, created_by) VALUES ('Eli', u) RETURNING id INTO eli;
  fp := pg_temp.new_folder('', 'pier');
  -- p1 10:00 with Orla confirmed; v1 10:10 in the same folder, so Orla is a guess there.
  p1 := pg_temp.new_asset('vf p1'); PERFORM pg_temp.new_file(p1, fp, 'p1.jpg');
  p2 := pg_temp.new_asset('vf p2'); PERFORM pg_temp.new_file(p2, fp, 'p2.jpg');
  v1 := pg_temp.new_video('vf v1'); PERFORM pg_temp.new_file(v1, fp, 'v1.mp4');
  v2 := pg_temp.new_video('vf v2'); PERFORM pg_temp.new_file(v2, fp, 'v2.mp4');
  v3 := pg_temp.new_video('vf v3'); PERFORM pg_temp.new_file(v3, fp, 'v3.mp4');
  v4 := pg_temp.new_video('vf v4'); PERFORM pg_temp.new_file(v4, fp, 'v4.mp4');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES
    (p1, 'exif', '2023-08-01 10:00:00', 'second'), (v1, 'video_tags', '2023-08-01 10:10:00', 'second');
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, person_id, person_status, decided_by, decided_at)
  VALUES (p1, mf, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1), orla, 'confirmed', u, now());
  PERFORM borrow_from_photos(NULL);
  PERFORM pg_temp.ok((pg_temp.vp(v1, orla)).status = 'probable', 'Orla is a guess in v1');
  DELETE FROM jobs;

  -- ---- The rows
  PERFORM pg_temp.fails(format($q$INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding)
    VALUES (%s, %s, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1))$q$, v1, mf), '23514', 'a face on a video needs its time');
  PERFORM pg_temp.fails(format($q$INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, video_ms, video_track)
    VALUES (%s, %s, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1), 1000, 0)$q$, p2, mf), '23514', 'a face on a photo has no time');
  PERFORM pg_temp.fails(format($q$INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, video_ms)
    VALUES (%s, %s, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1), 1000)$q$, v1, mf), '23514', 'the time goes with a track');
  PERFORM pg_temp.fails(format($q$INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, video_ms, video_track)
    VALUES (%s, %s, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1), -1, 0)$q$, v1, mf), '23514', 'no time before the start');
  f1 := pg_temp.vface(v1, mf, 12000, 0);
  f2 := pg_temp.vface(v1, mf, 31500, 0);
  f3 := pg_temp.vface(v1, mf, 20000, 1, pg_temp.axis(512, 2));
  PERFORM pg_temp.ok((SELECT count(*) FROM faces WHERE asset_id = v1) = 3, 'faces on a video, each with its time');
  PERFORM pg_temp.fails(format('UPDATE faces SET video_ms = NULL, video_track = NULL WHERE id = %s', f1), '23514',
    'a video face keeps its time');
  INSERT INTO face_clusters (model_id) VALUES (mf) RETURNING id INTO c1;
  PERFORM pg_temp.fails(format('UPDATE faces SET cluster_id = %s WHERE id = %s', c1, f1), '23514', 'a video face is never in a group');
  SELECT revision INTO rev FROM faces WHERE id = f2;
  UPDATE faces SET video_ms = 32000 WHERE id = f2;
  PERFORM pg_temp.ok((SELECT revision FROM faces WHERE id = f2) = rev + 1, 'a new time is a new revision');
  PERFORM pg_temp.fails(format('UPDATE assets SET video_faces_at = now() WHERE id = %s', p1), '23514', 'video_faces_at only on videos');
  UPDATE assets SET video_faces_at = now() WHERE id = v1;
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM jobs WHERE job_type = 'borrow_from_photos'), 'new video faces queue no rule');

  -- ---- A confirmed face confirms the person in the video, replacing the guess
  PERFORM pg_temp.confirm(f1, orla, u);
  r := pg_temp.vp(v1, orla);
  PERFORM pg_temp.ok(r.status = 'confirmed' AND r.source = 'video_face' AND r.decided_by = u
                     AND r.decided_at = (SELECT decided_at FROM faces WHERE id = f1) AND r.photo_count = 1,
    format('the guess becomes a confirmation from the face, its count kept (%s)', r));
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM jobs WHERE job_type = 'borrow_from_photos'),
    'a video face is not near anything: no rule is queued');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM borrow_from_photos(ARRAY[v1])), 'the rule leaves it alone');
  PERFORM pg_temp.confirm(f2, orla, u);
  PERFORM pg_temp.ok((SELECT count(*) FROM video_people WHERE asset_id = v1) = 1, 'a second face of Orla: still one row');

  -- Kept while a face is confirmed.
  t := clock_timestamp();
  PERFORM pg_temp.fails(format($q$UPDATE video_people SET status = 'removed', decided_at = '%s' WHERE asset_id = %s AND person_id = %s$q$,
    t, v1, orla), '23001', 'not removed while her face is confirmed');
  PERFORM pg_temp.fails(format($q$UPDATE video_people SET status = 'probable', decided_by = NULL, decided_at = NULL
    WHERE asset_id = %s AND person_id = %s$q$, v1, orla), '23001', 'nor turned back into a guess');
  PERFORM pg_temp.fails(format('DELETE FROM video_people WHERE asset_id = %s AND person_id = %s', v1, orla), '23001', 'nor deleted');

  -- One face cleared: the other keeps her. The last one cleared: the row goes and the guess comes back.
  PERFORM pg_temp.clear(f2);
  PERFORM pg_temp.ok((pg_temp.vp(v1, orla)).status = 'confirmed', 'another confirmed face keeps her');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM jobs WHERE job_type = 'borrow_from_photos'), 'nothing queued yet');
  PERFORM pg_temp.clear(f1);
  PERFORM pg_temp.ok((pg_temp.vp(v1, orla)).status IS NULL, 'the last one cleared: the confirmation from faces goes');
  PERFORM pg_temp.ok(pg_temp.queued('borrow_from_photos') = ARRAY[v1], 'and the video is queued for the rule');
  PERFORM borrow_from_photos(ARRAY[v1]);
  PERFORM pg_temp.ok((pg_temp.vp(v1, orla)).status = 'probable', 'the guess comes back');
  DELETE FROM jobs;

  -- Confirmed as somebody else: the first person's row goes, the second is confirmed. Unknown and not a
  -- face are decisions on video faces too.
  PERFORM pg_temp.confirm(f3, bram, u);
  PERFORM pg_temp.ok((pg_temp.vp(v1, bram)).source = 'video_face', 'Bram confirmed from his face');
  PERFORM pg_temp.confirm(f3, cass, u);
  PERFORM pg_temp.ok((pg_temp.vp(v1, bram)).status IS NULL AND (pg_temp.vp(v1, cass)).status = 'confirmed', 'renamed to Cass');
  UPDATE faces SET person_id = NULL, person_status = 'ignored', decided_by = u, decided_at = clock_timestamp() WHERE id = f3;
  PERFORM pg_temp.ok((pg_temp.vp(v1, cass)).status IS NULL, 'marked unknown: Cass goes from the video');
  UPDATE faces SET person_status = 'not_a_face', decided_at = clock_timestamp() WHERE id = f3;
  PERFORM pg_temp.fails(format('DELETE FROM faces WHERE id = %s', f3), '23001', 'a decided video face is not deleted');
  DELETE FROM jobs;

  -- A removal is overruled by a confirmed face (the newer decision).
  INSERT INTO video_people (asset_id, person_id, source, status, decided_by, decided_at)
  VALUES (v2, dana, 'human', 'removed', u, clock_timestamp());
  f4 := pg_temp.vface(v2, mf, 5000, 0, pg_temp.axis(512, 3));
  PERFORM pg_temp.confirm(f4, dana, u);
  PERFORM pg_temp.ok((pg_temp.vp(v2, dana)).status = 'confirmed' AND (pg_temp.vp(v2, dana)).source = 'video_face',
    'a confirmed face overrules a removal');

  -- Already confirmed by a member: source and decider stay, the time moves on, so undoing the older
  -- change cannot turn it back into a guess.
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (v3, 'video_tags', '2023-08-01 10:20:00', 'second');
  PERFORM borrow_from_photos(ARRAY[v3]);
  PERFORM pg_temp.ok((pg_temp.vp(v3, orla)).status = 'probable', 'Orla is a guess in v3');
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (u, 'video_people.bulk', 'asset') RETURNING id INTO ch;
  PERFORM start_change(ch, 'video_people');
  UPDATE video_people SET status = 'confirmed', decided_by = u, decided_at = clock_timestamp() WHERE asset_id = v3 AND person_id = orla;
  PERFORM set_config('mm.change_id', '', true);
  f5 := pg_temp.vface(v3, mf, 2000, 0);
  PERFORM pg_temp.confirm(f5, orla, u);
  r := pg_temp.vp(v3, orla);
  PERFORM pg_temp.ok(r.source = 'same_folder_photos' AND r.decided_at = (SELECT decided_at FROM faces WHERE id = f5),
    'a member''s confirmation keeps its source and takes the face''s time');
  UPDATE changes SET undone_at = now(), undone_by = u WHERE id = ch RETURNING undo_matched, undo_changed INTO r;
  PERFORM pg_temp.ok(r.undo_changed = 0 AND (pg_temp.vp(v3, orla)).status = 'confirmed',
    format('the undo does not match and changes nothing (%s)', r));
  PERFORM pg_temp.clear(f5);
  PERFORM pg_temp.ok((pg_temp.vp(v3, orla)).status = 'confirmed', 'clearing the face keeps a member''s own confirmation');
  DELETE FROM jobs;

  -- ---- A removal bars suggestions on the video's faces
  f6 := pg_temp.vface(v4, mf, 9000, 0, pg_temp.axis(512, 4));
  UPDATE faces SET person_id = eli, person_status = 'suggested', match_score = 0.6 WHERE id = f6;
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (u, 'video_people.bulk', 'asset') RETURNING id INTO ch;
  PERFORM start_change(ch, 'video_people');
  INSERT INTO video_people (asset_id, person_id, source, status, decided_by, decided_at)
  VALUES (v4, eli, 'human', 'removed', u, clock_timestamp());
  PERFORM set_config('mm.change_id', '', true);
  PERFORM pg_temp.ok((SELECT person_status = 'none' AND person_id IS NULL FROM faces WHERE id = f6),
    'removing Eli takes back his suggestion on the video''s face');
  PERFORM pg_temp.fails(format($q$UPDATE faces SET person_id = %s, person_status = 'suggested', match_score = 0.6 WHERE id = %s$q$, eli, f6),
    '23514', 'and he is never suggested there again');
  UPDATE faces SET person_id = bram, person_status = 'suggested', match_score = 0.6 WHERE id = f6;
  PERFORM pg_temp.ok(true, 'somebody else may be suggested');
  UPDATE faces SET person_id = NULL, person_status = 'none', match_score = NULL WHERE id = f6;
  PERFORM pg_temp.ok(enqueue_job('suggest_people', 'asset:' || v4, v4) IS NOT NULL, 'suggestions for a video''s faces');
  DELETE FROM jobs;
  -- The person-in-video removal itself was a new row; a removal undone as an update queues suggestions.
  UPDATE video_people SET status = 'confirmed', decided_at = clock_timestamp() WHERE asset_id = v4 AND person_id = eli;
  PERFORM pg_temp.ok(pg_temp.queued('suggest_people') = ARRAY[v4], 'overruling a removal asks for suggestions again');
  DELETE FROM jobs;

  -- ---- Merging
  -- On v2 Dana is confirmed from her face and Eli was removed; merging Dana into Eli moves the face,
  -- and the confirmation wins over the removal.
  UPDATE faces SET person_id = bram, person_status = 'suggested', match_score = 0.6 WHERE id = f6;
  INSERT INTO video_people (asset_id, person_id, source, status, decided_by, decided_at)
  VALUES (v2, eli, 'human', 'removed', u, clock_timestamp());
  PERFORM merge_persons(dana, eli);
  r := pg_temp.vp(v2, eli);
  PERFORM pg_temp.ok(r.status = 'confirmed' AND (pg_temp.vp(v2, dana)).status IS NULL
                     AND (SELECT person_id FROM faces WHERE id = f4) = eli,
    format('the face and its confirmation move to Eli, over his removal (%s)', r));
  -- Cass is suggested on a face of v2, from which Bram is removed: merging Cass into Bram drops that
  -- suggestion (it would be refused after the move) and keeps Bram's own suggestion on v4.
  g1 := pg_temp.vface(v2, mf, 7000, 1, pg_temp.axis(512, 5));
  UPDATE faces SET person_id = cass, person_status = 'suggested', match_score = 0.6 WHERE id = g1;
  INSERT INTO video_people (asset_id, person_id, source, status, decided_by, decided_at)
  VALUES (v2, bram, 'human', 'removed', u, clock_timestamp());
  PERFORM merge_persons(cass, bram);
  PERFORM pg_temp.ok((SELECT person_status = 'none' FROM faces WHERE id = g1), 'a suggestion the merge rules out is dropped');
  PERFORM pg_temp.ok((SELECT person_id = bram AND person_status = 'suggested' FROM faces WHERE id = f6),
    'other suggestions keep their person');

  -- ---- Group suggestions look only at photo faces
  DELETE FROM face_clusters;
  INSERT INTO face_clusters (model_id) VALUES (mf) RETURNING id INTO c1;
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, cluster_id)
  VALUES (p2, mf, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.near(6, 1, 7), c1) RETURNING id INTO g1;
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, cluster_id)
  VALUES (pg_temp.new_asset('vf p3'), mf, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.near(6, 1, 7), c1) RETURNING id INTO g2;
  f1 := pg_temp.vface(v3, mf, 3000, 1, pg_temp.near(6, 0.95, 8));
  PERFORM pg_temp.confirm(f1, orla, u);
  PERFORM pg_temp.ok(suggest_face_clusters(0.5) = 0, 'a confirmed video face names no group');
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, person_id, person_status, decided_by, decided_at)
  VALUES (pg_temp.new_asset('vf p4'), mf, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.near(6, 0.8, 9), orla, 'confirmed', u, now())
  RETURNING id INTO f2;
  -- Two statements: a query does not see what a function it calls has written.
  PERFORM pg_temp.ok(suggest_face_clusters(0.5) = 1, 'a confirmed photo face names the group');
  PERFORM pg_temp.ok((SELECT match_face_id = f2 AND abs(match_score - 0.8) < 0.01 FROM face_clusters WHERE id = c1),
    'the photo face, though the video face is closer');
  DELETE FROM jobs;

  -- ---- The jobs
  PERFORM pg_temp.ok((SELECT executor = 'nas' FROM job_types WHERE job_type = 'sample_video_frames')
                     AND (SELECT priority FROM job_types WHERE job_type = 'sample_video_frames')
                       < (SELECT priority FROM job_types WHERE job_type = 'make_playback'),
    'frames are taken in the playback lane, after the copies');
  PERFORM pg_temp.ok((SELECT executor = 'worker' FROM job_types WHERE job_type = 'detect_video_faces')
                     AND (SELECT priority FROM job_types WHERE job_type = 'detect_video_faces')
                       < (SELECT min(priority) FROM job_types WHERE job_type IN ('detect_faces', 'embed_image', 'cluster_faces')),
    'video faces after all photo work');
  PERFORM enqueue_job('sample_video_frames', 'asset:' || v1, v1);
  PERFORM enqueue_job('detect_video_faces', 'asset:' || v1, v1,
    '{"frames": [{"ms": 1000, "width": 768, "height": 576}, {"ms": 11000, "width": 768, "height": 576}, {"ms": 21000, "width": 768, "height": 576}]}');
  PERFORM pg_temp.ok((SELECT count(*) FROM jobs WHERE asset_id = v1) = 2, 'both jobs for a video');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('sample_video_frames', 'asset:%s', %s)$q$, p1, p1), '23514', 'no frames of a photo');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('detect_video_faces', 'asset:%s', %s, '{"frames": [{"ms": 0, "width": 1, "height": 1}]}')$q$, p1, p1),
    '23514', 'no video face job for a photo');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('sample_video_frames', 'video:%s', %s)$q$, v2, v2), '23514', 'keys are asset:<id>');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('detect_video_faces', 'asset:%s', %s)$q$, v2, v2), '23514', 'the frames are needed');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('detect_video_faces', 'asset:%s', %s, '{"frames": []}')$q$, v2, v2), '23514', 'at least one frame');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('detect_video_faces', 'asset:%s', %s, '{"frames": {"ms": 0}}')$q$, v2, v2), '23514', 'frames are a list');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('detect_video_faces', 'asset:%s', %s, '{"frames": [{"ms": 1.5, "width": 1, "height": 1}]}')$q$, v2, v2),
    '23514', 'a whole number of ms');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('detect_video_faces', 'asset:%s', %s, '{"frames": [{"ms": 10, "width": 1}]}')$q$, v2, v2),
    '23514', 'with its size');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('detect_video_faces', 'asset:%s', %s, jsonb_build_object('frames',
    (SELECT jsonb_agg(jsonb_build_object('ms', i, 'width', 1, 'height', 1)) FROM generate_series(1, 401) i)))$q$, v2, v2),
    '23514', 'at most 400 frames');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('detect_faces', 'asset:%s', %s)$q$, v2, v2), '23514', 'still no photo face job for a video');
  PERFORM pg_temp.fails(format($q$SELECT enqueue_job('embed_image', 'asset:%s', %s)$q$, v2, v2), '23514', 'nor a search embedding');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_embeddings (asset_id, model_id, embedding)
    VALUES (%s, %s, pg_temp.axis(768, 1))$q$, v2, pg_temp.new_model('embedding', 'v1')), '23514', 'videos still get no search embedding');
END $$;
ROLLBACK;
