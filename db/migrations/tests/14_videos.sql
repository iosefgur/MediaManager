\ir helpers.sql
-- Videos (0017): their columns, no AI, dates and places from the file, stream links.
CREATE FUNCTION pg_temp.new_video(p_seed text) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
  VALUES ('video', sha256(p_seed::bytea), 50000000, 'video/mp4') RETURNING id
$$;
BEGIN;
DO $$
DECLARE u bigint; img bigint; vid bigint; mf bigint; me bigint; t bigint; ch bigint; sess bigint;
        r record; n integer;
BEGIN
  u := pg_temp.new_user('member1');
  img := pg_temp.new_asset('photo');
  vid := pg_temp.new_video('video');

  -- ---- Columns and checks
  UPDATE assets SET duration_ms = 42500, video_codec = 'h264', audio_codec = 'aac', width = 1080, height = 1920,
                    orientation = 6, camera_make = 'Synthetic', camera_model = 'Phone 1'
  WHERE id = vid;
  PERFORM pg_temp.ok((SELECT asset_type = 'video' AND duration_ms = 42500 AND orientation = 6 FROM assets WHERE id = vid),
    'a video keeps its duration, codecs and turn');
  PERFORM pg_temp.fails(format('UPDATE assets SET duration_ms = 1000 WHERE id = %s', img), '23514', 'an image has no duration');
  PERFORM pg_temp.fails(format('UPDATE assets SET video_codec = ''h264'' WHERE id = %s', img), '23514', 'an image has no video codec');
  PERFORM pg_temp.fails(format('UPDATE assets SET duration_ms = 0 WHERE id = %s', vid), '23514', 'a duration is positive');
  PERFORM pg_temp.fails(format('UPDATE assets SET video_codec = '''' WHERE id = %s', vid), '23514', 'no empty codec');
  PERFORM pg_temp.fails(format('UPDATE assets SET orientation = 2 WHERE id = %s', vid), '23514', 'a video is only turned, never mirrored');
  UPDATE assets SET orientation = 2 WHERE id = img;
  PERFORM pg_temp.fails($q$INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
    VALUES ('video', sha256('v2'::bytea), 10, 'image/jpeg')$q$, '23514', 'a video has a video MIME type');
  PERFORM pg_temp.fails($q$INSERT INTO assets (content_hash, byte_size, mime_type)
    VALUES (sha256('i2'::bytea), 10, 'video/mp4')$q$, '23514', 'an image has no video MIME type');
  PERFORM pg_temp.fails($q$INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
    VALUES ('audio', sha256('a2'::bytea), 10, 'audio/mpeg')$q$, '23514', 'only images and videos');
  PERFORM pg_temp.fails(format('UPDATE assets SET asset_type = ''image'', mime_type = ''image/jpeg'' WHERE id = %s', vid),
    '23001', 'the type never changes');
  PERFORM pg_temp.ok((SELECT count(*) FROM pg_indexes WHERE indexname = 'assets_video_timeline') = 1, 'videos have a timeline index');

  -- ---- read_error by type
  UPDATE assets SET read_error = 'corrupt_video' WHERE id = vid;
  PERFORM pg_temp.fails(format('UPDATE assets SET read_error = ''corrupt_image'' WHERE id = %s', vid), '23514', 'a video is not a corrupt image');
  PERFORM pg_temp.fails(format('UPDATE assets SET read_error = ''corrupt_video'' WHERE id = %s', img), '23514', 'an image is not a corrupt video');
  UPDATE assets SET read_error = 'image_too_large' WHERE id = img;
  UPDATE assets SET read_error = NULL WHERE id IN (img, vid);

  -- ---- No AI for videos
  mf := pg_temp.new_model('face', 'v1');
  me := pg_temp.new_model('embedding', 'v1');
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding)
  VALUES (img, mf, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1));
  PERFORM pg_temp.fails(format($q$INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding)
    VALUES (%s, %s, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1))$q$, vid, mf), '23514', 'no faces on a video');
  PERFORM pg_temp.fails(format('UPDATE faces SET asset_id = %s WHERE asset_id = %s', vid, img), '23514', 'a face cannot move to a video');
  INSERT INTO asset_embeddings (asset_id, model_id, embedding) VALUES (img, me, pg_temp.axis(768, 1));
  PERFORM pg_temp.fails(format('INSERT INTO asset_embeddings (asset_id, model_id, embedding) VALUES (%s, %s, pg_temp.axis(768, 1))', vid, me),
    '23514', 'no search embedding of a video');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_descriptions (asset_id, source, model_id, language, body, status)
    VALUES (%s, 'ai', %s, 'en', 'synthetic', 'auto')$q$, vid, me), '23514', 'no AI description of a video');
  INSERT INTO asset_descriptions (asset_id, source, language, body, status, decided_by, decided_at)
  VALUES (vid, 'human', 'he', 'synthetic family text', 'confirmed', u, now());
  PERFORM pg_temp.ok((SELECT count(*) FROM asset_descriptions WHERE asset_id = vid) = 1, 'people describe videos');
  INSERT INTO tags (name) VALUES ('beach') RETURNING id INTO t;
  INSERT INTO asset_tags (asset_id, tag_id, source, status, decided_by, decided_at) VALUES (vid, t, 'human', 'confirmed', u, now());
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_tags (asset_id, tag_id, source, status, model_id)
    VALUES (%s, (SELECT id FROM tags WHERE name = 'beach'), 'ai', 'auto', %s)
    ON CONFLICT DO NOTHING$q$, vid, me), '23514', 'no AI tags on a video');
  INSERT INTO tags (name, kind) VALUES ('Summer', 'season') RETURNING id INTO t;
  INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (vid, t, 'rule', 'auto');
  PERFORM pg_temp.ok((SELECT count(*) FROM asset_tags WHERE asset_id = vid) = 2, 'rule and family tags on videos');

  PERFORM pg_temp.fails(format('SELECT enqueue_job(''detect_faces'', ''asset:%s'', %s)', vid, vid), '23514', 'no face job for a video');
  PERFORM pg_temp.fails(format('SELECT enqueue_job(''embed_image'', ''asset:%s'', %s)', vid, vid), '23514', 'no embedding job for a video');
  PERFORM pg_temp.fails(format('SELECT enqueue_job(''describe_image'', ''asset:%s'', %s)', vid, vid), '23514', 'no caption job for a video');
  PERFORM pg_temp.fails(format('SELECT enqueue_job(''suggest_people'', ''asset:%s'', %s)', vid, vid), '23514', 'no people suggestions for a video');
  PERFORM pg_temp.fails(format('SELECT enqueue_job(''answer_question'', ''question:1'', %s)', vid), '23514', 'no AI answers about a video');
  PERFORM enqueue_job('extract_metadata', 'asset:' || vid, vid);
  PERFORM enqueue_job('make_previews', 'asset:' || vid, vid);
  PERFORM enqueue_job('derive_tags', 'asset:' || vid, vid);
  PERFORM enqueue_job('write_xmp', 'asset:' || vid, vid);
  PERFORM enqueue_job('detect_faces', 'asset:' || img, img);
  PERFORM enqueue_job('suggest_people', 'person:1', NULL, '{"person_id": 1}');
  PERFORM pg_temp.ok((SELECT count(*) FROM jobs WHERE asset_id = vid) = 4, 'a video gets the file jobs');
  PERFORM pg_temp.ok((SELECT count(*) FROM jobs WHERE job_type IN ('detect_faces', 'suggest_people')) = 2,
    'photos and people keep their AI jobs');

  -- ---- Dates from the video file
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (vid, 'folder', '2019-07-01', 'month');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision, utc_offset_minutes)
  VALUES (vid, 'video_tags', '2019-07-12 14:03:22', 'second', 60);
  PERFORM pg_temp.ok((SELECT taken_source = 'video_tags' AND taken_at = '2019-07-12 14:03:22' FROM assets WHERE id = vid),
    'the creation time in the file beats the folder');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (vid, 'file_name', '2019-07-13 10:00:00', 'second');
  PERFORM pg_temp.ok((SELECT taken_source FROM assets WHERE id = vid) = 'video_tags', 'and the file name');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_dates (asset_id, source, taken_at, precision)
    VALUES (%s, 'video_tags', '2019-07-12', 'day')$q$, vid), '23505', 'one claim from the video tags');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision, status, decided_by, decided_at)
  VALUES (vid, 'human', '2018-01-01', 'year', 'confirmed', u, now());
  PERFORM pg_temp.ok((SELECT taken_source FROM assets WHERE id = vid) = 'human', 'a person still wins');
  PERFORM pg_temp.fails(format('DELETE FROM asset_dates WHERE asset_id = %s AND source = ''human''', vid), '23001', 'and is protected');

  -- ---- Places from the video file
  INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (vid, 'video_gps', 45.5, 9.25, 'auto');
  PERFORM pg_temp.ok((SELECT location_source = 'video_gps' AND lat = 45.5 AND NOT location_is_approximate FROM assets WHERE id = vid),
    'the position in the file takes effect');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, lat, lon, status)
    VALUES (%s, 'video_gps', 1, 1, 'auto')$q$, vid), '23505', 'one position from the file');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, lat, lon, status)
    VALUES (%s, 'video_gps', 1, 1, 'suggested')$q$, img), '23514', 'a position from the file is never a suggestion');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, lat, lon, status)
    VALUES (%s, 'video_gps', 0, 0, 'auto')$q$, img), '23514', '0,0 is no position');
  -- An upsert written for 0004 still finds the unique index; and one that names video_gps.
  INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (img, 'exif_gps', 10, 20, 'auto')
  ON CONFLICT (asset_id, source) WHERE source IN ('exif_gps', 'xmp') DO UPDATE SET lat = EXCLUDED.lat, lon = EXCLUDED.lon;
  INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (img, 'exif_gps', 11, 21, 'auto')
  ON CONFLICT (asset_id, source) WHERE source IN ('exif_gps', 'xmp') DO UPDATE SET lat = EXCLUDED.lat, lon = EXCLUDED.lon;
  INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (vid, 'video_gps', 46, 10, 'auto')
  ON CONFLICT (asset_id, source) WHERE source IN ('exif_gps', 'video_gps', 'xmp') DO UPDATE SET lat = EXCLUDED.lat, lon = EXCLUDED.lon;
  PERFORM pg_temp.ok((SELECT lat FROM assets WHERE id = img) = 11 AND (SELECT lat FROM assets WHERE id = vid) = 46,
    'upserts of positions from the file work');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'asset_locations'::regclass
                                 AND pg_get_constraintdef(oid) LIKE '%CASE%exif_gps%' AND conname <> 'asset_locations_source_status_check')
                     AND EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'asset_locations_evidence_check'),
    'one status check, and the evidence check is kept');

  -- Undoing a bulk place brings back the position in the video file.
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (u, 'places.bulk', 'asset') RETURNING id INTO ch;
  PERFORM start_change(ch, 'bulk_location');
  UPDATE asset_locations SET status = 'rejected', decided_by = u, decided_at = now(), batch_id = ch
  WHERE asset_id = vid AND source = 'video_gps';
  INSERT INTO asset_locations (asset_id, source, lat, lon, status, decided_by, decided_at, batch_id)
  VALUES (vid, 'human', 30, 40, 'confirmed', u, now(), ch);
  PERFORM pg_temp.ok((SELECT lat FROM assets WHERE id = vid) = 30, 'the bulk place took effect on the video');
  UPDATE changes SET undone_at = now(), undone_by = u WHERE id = ch RETURNING * INTO r;
  PERFORM pg_temp.ok(r.undo_matched = 2 AND r.undo_changed = 2
                     AND (SELECT location_source = 'video_gps' AND lat = 46 FROM assets WHERE id = vid),
    'after undo the position in the video counts again');

  -- ---- Sets, ratings and the user data of an overwritten video
  INSERT INTO user_asset_state (user_id, asset_id, rating, is_favourite) VALUES (u, vid, 5, true);
  PERFORM pg_temp.ok((SELECT rating FROM user_asset_state WHERE asset_id = vid) = 5, 'videos are rated');

  -- ---- Stream links
  INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (sha256('session'::bytea), u, now() + interval '90 days')
  RETURNING id INTO sess;
  INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at)
  VALUES (sha256('link 1'::bytea), sess, vid, now() + interval '6 hours');
  PERFORM pg_temp.fails(format($q$INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at)
    VALUES (sha256('link 2'::bytea), %s, %s, now() + interval '6 hours')$q$, sess, img), '23514', 'only videos are streamed');
  PERFORM pg_temp.fails(format($q$INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at)
    VALUES (sha256('link 3'::bytea), %s, %s, now() + interval '25 hours')$q$, sess, vid), '23514', 'a link lasts at most a day');
  PERFORM pg_temp.fails(format($q$INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at)
    VALUES ('\x01', %s, %s, now() + interval '1 hour')$q$, sess, vid), '23514', 'only the SHA-256 is stored');
  PERFORM pg_temp.fails(format($q$INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at)
    VALUES (sha256('link 1'::bytea), %s, %s, now() + interval '1 hour')$q$, sess, vid), '23505', 'tokens are unique');
  DELETE FROM sessions WHERE id = sess;
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM stream_links), 'ending the session removes its links');
  SELECT count(*) INTO n FROM stream_links;
  PERFORM pg_temp.ok(n = 0, 'nothing left');
END $$;
ROLLBACK;
