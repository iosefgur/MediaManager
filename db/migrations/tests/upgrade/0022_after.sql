-- After 0022: every existing face is a photo face, groups and guesses are untouched, every check is
-- valid, and the upgraded video takes faces: a confirmed one confirms the person, replacing the guess.
\ir ../helpers.sql
BEGIN;
DO $$
DECLARE u bigint; mf bigint; vid bigint; vid2 bigint; who bigint; other bigint; vf bigint; r record;
BEGIN
  SELECT id INTO u FROM users WHERE username = 'upgrade_member';
  SELECT id INTO mf FROM ai_models WHERE kind = 'face' AND is_active;
  SELECT id INTO vid FROM assets WHERE content_hash = sha256('upgrade 0022 video'::bytea);
  SELECT id INTO vid2 FROM assets WHERE content_hash = sha256('upgrade 0022 video 2'::bytea);
  SELECT id INTO who FROM persons WHERE name = 'Upgrade Face Person';
  SELECT id INTO other FROM persons WHERE name = 'Upgrade Other Person';

  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM pg_constraint
                                 WHERE conrelid IN ('faces'::regclass, 'assets'::regclass, 'video_people'::regclass, 'jobs'::regclass)
                                   AND NOT convalidated), 'every check is validated');
  PERFORM pg_temp.ok((SELECT count(*) FROM faces) = 3 AND NOT EXISTS (SELECT 1 FROM faces WHERE video_ms IS NOT NULL OR video_track IS NOT NULL),
    'existing faces are photo faces');
  PERFORM pg_temp.ok((SELECT count(*) FROM faces WHERE cluster_id IS NOT NULL) = 2 AND (SELECT max(revision) FROM faces) = 1,
    'the group is kept and no face changed');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM assets WHERE video_faces_at IS NOT NULL), 'no video was looked at yet');
  PERFORM pg_temp.ok((SELECT status = 'probable' AND source = 'same_folder_photos' FROM video_people WHERE asset_id = vid AND person_id = who)
                     AND (SELECT status = 'confirmed' AND source = 'human' FROM video_people WHERE asset_id = vid2 AND person_id = other),
    'the people of videos are unchanged');
  PERFORM pg_temp.ok((SELECT array_agg(job_type ORDER BY job_type) FROM jobs) = ARRAY['make_playback', 'suggest_people'],
    'queued jobs are kept');
  PERFORM pg_temp.ok((SELECT count(*) FROM job_types WHERE job_type IN ('sample_video_frames', 'detect_video_faces')) = 2,
    'the new job types exist');

  -- The trial: frames, then faces, for the upgraded video.
  PERFORM enqueue_job('sample_video_frames', 'asset:' || vid, vid);
  PERFORM enqueue_job('detect_video_faces', 'asset:' || vid, vid, '{"frames": [{"ms": 1000, "width": 1024, "height": 576}]}');
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, video_ms, video_track)
  VALUES (vid, mf, 0.4, 0.3, 0.1, 0.15, 0.8, pg_temp.axis(512, 1), 1000, 0) RETURNING id INTO vf;
  UPDATE assets SET video_faces_at = now() WHERE id = vid;
  UPDATE faces SET person_id = who, person_status = 'confirmed', decided_by = u, decided_at = clock_timestamp() WHERE id = vf;
  SELECT * INTO r FROM video_people WHERE asset_id = vid AND person_id = who;
  PERFORM pg_temp.ok(r.status = 'confirmed' AND r.source = 'video_face' AND r.decided_by = u,
    format('a confirmed face replaces the guess (%s)', r));
  PERFORM pg_temp.ok(enqueue_job('suggest_people', 'asset:' || vid, vid) IS NOT NULL, 'the video''s faces get suggestions');
END $$;
ROLLBACK;
