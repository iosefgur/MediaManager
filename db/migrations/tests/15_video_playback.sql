\ir helpers.sql
-- Playback copies of videos (0018): their state on assets, the job, and stream links by kind.
CREATE FUNCTION pg_temp.new_video(p_seed text) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
  VALUES ('video', sha256(p_seed::bytea), 50000000, 'video/x-msvideo') RETURNING id
$$;
BEGIN;
DO $$
DECLARE u bigint; img bigint; vid bigint; sess bigint; j bigint; r record;
BEGIN
  u := pg_temp.new_user('member1');
  img := pg_temp.new_asset('photo');
  vid := pg_temp.new_video('video');

  -- ---- State on assets: pending (neither), ready (playback_at) or failed (playback_error)
  PERFORM pg_temp.ok((SELECT playback_at IS NULL AND playback_error IS NULL FROM assets WHERE id = vid),
    'a new video waits for its copy');
  UPDATE assets SET playback_at = now() WHERE id = vid;
  PERFORM pg_temp.fails(format('UPDATE assets SET playback_error = ''cannot_convert'' WHERE id = %s', vid), '23514',
    'a copy is either made or failed, not both');
  UPDATE assets SET playback_at = NULL, playback_error = 'cannot_convert' WHERE id = vid;
  UPDATE assets SET playback_error = 'timed_out' WHERE id = vid;
  PERFORM pg_temp.fails(format('UPDATE assets SET playback_error = ''io_error'' WHERE id = %s', vid), '23514',
    'only known reasons');
  PERFORM pg_temp.fails(format('UPDATE assets SET playback_error = '''' WHERE id = %s', vid), '23514', 'no empty reason');
  UPDATE assets SET playback_error = NULL, playback_at = now() WHERE id = vid;
  PERFORM pg_temp.fails(format('UPDATE assets SET playback_at = now() WHERE id = %s', img), '23514', 'an image has no playback copy');
  PERFORM pg_temp.fails(format('UPDATE assets SET playback_error = ''cannot_convert'' WHERE id = %s', img), '23514',
    'nor a failed one');
  PERFORM pg_temp.fails($q$INSERT INTO assets (content_hash, byte_size, mime_type, playback_at)
    VALUES (sha256('i2'::bytea), 10, 'image/jpeg', now())$q$, '23514', 'not even when inserted');

  -- ---- The job: videos only, on the NAS runner
  PERFORM pg_temp.ok((SELECT executor = 'nas' AND lease_seconds = 300 FROM job_types WHERE job_type = 'make_playback'),
    'make_playback runs on the NAS runner with a 300 s lease');
  j := enqueue_job('make_playback', 'asset:' || vid, vid);
  PERFORM pg_temp.ok(j IS NOT NULL AND enqueue_job('make_playback', 'asset:' || vid, vid) = j, 'one live job per video');
  PERFORM pg_temp.fails(format('SELECT enqueue_job(''make_playback'', ''asset:%s'', %s)', img, img), '23514',
    'no playback copy of an image');
  PERFORM pg_temp.fails($q$SELECT enqueue_job('make_playback', 'asset:none')$q$, '23514', 'a playback job names its video');
  PERFORM pg_temp.fails(format('SELECT enqueue_job(''detect_faces'', ''asset:%s'', %s)', vid, vid), '23514',
    'videos still get no AI');
  SELECT * INTO r FROM claim_jobs('nas', '{make_playback}', 5);
  PERFORM pg_temp.ok(r.id = j AND r.asset_id = vid, 'a lane that claims only make_playback gets it');
  PERFORM pg_temp.ok(heartbeat_job(r.id, r.lease_token, '{"done": 30, "total": 120}') > now() + interval '290 seconds',
    'heartbeats keep the lease');
  PERFORM pg_temp.ok(finish_job(r.id, r.lease_token) = 'finished', 'and it finishes');

  -- ---- Stream links of both kinds
  INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (sha256('session'::bytea), u, now() + interval '90 days')
  RETURNING id INTO sess;
  INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at)
  VALUES (sha256('link 1'::bytea), sess, vid, now() + interval '6 hours');
  INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at, kind)
  VALUES (sha256('link 2'::bytea), sess, vid, now() + interval '6 hours', 'playback');
  PERFORM pg_temp.ok((SELECT kind FROM stream_links WHERE token_hash = sha256('link 1'::bytea)) = 'original',
    'a link is for the original unless it says otherwise');
  PERFORM pg_temp.fails(format($q$INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at, kind)
    VALUES (sha256('link 3'::bytea), %s, %s, now() + interval '6 hours', 'thumb')$q$, sess, vid), '23514', 'only the two kinds');
  PERFORM pg_temp.fails(format($q$INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at, kind)
    VALUES (sha256('link 4'::bytea), %s, %s, now() + interval '6 hours', 'playback')$q$, sess, img), '23514',
    'playback links are for videos too');
  DELETE FROM sessions WHERE id = sess;
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM stream_links), 'ending the session removes links of both kinds');
END $$;
ROLLBACK;
