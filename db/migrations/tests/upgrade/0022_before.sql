-- Runs on a database migrated up to 0021 and is committed: a photo with a confirmed face and a group
-- of two unnamed photo faces, a video taken ten minutes after the photo in the same folder with its
-- guess, a second video with a person added by hand, and queued jobs. 0022_after.sql checks them.
-- All data is synthetic.
\ir ../helpers.sql
DO $$
DECLARE u bigint; mf bigint; f bigint; img bigint; img2 bigint; img3 bigint; vid bigint; vid2 bigint;
        who bigint; other bigint; c bigint;
BEGIN
  u := pg_temp.new_user('upgrade_member');
  mf := use_ai_model('face', 'local', 'synthetic-face', 'v1');
  f := pg_temp.new_folder('', 'upgrade faces');
  img := pg_temp.new_asset('upgrade 0022 photo'); PERFORM pg_temp.new_file(img, f, 'p.jpg');
  img2 := pg_temp.new_asset('upgrade 0022 photo 2'); PERFORM pg_temp.new_file(img2, f, 'p2.jpg');
  img3 := pg_temp.new_asset('upgrade 0022 photo 3'); PERFORM pg_temp.new_file(img3, f, 'p3.jpg');
  INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
  VALUES ('video', sha256('upgrade 0022 video'::bytea), 90000000, 'video/mp4') RETURNING id INTO vid;
  PERFORM pg_temp.new_file(vid, f, 'v.mp4');
  INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
  VALUES ('video', sha256('upgrade 0022 video 2'::bytea), 90000000, 'video/mp4') RETURNING id INTO vid2;
  PERFORM pg_temp.new_file(vid2, f, 'v2.mp4');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES
    (img, 'exif', '2021-04-04 12:00:00', 'second'), (vid, 'video_tags', '2021-04-04 12:10:00', 'second');
  INSERT INTO persons (name, created_by) VALUES ('Upgrade Face Person', u) RETURNING id INTO who;
  INSERT INTO persons (name, created_by) VALUES ('Upgrade Other Person', u) RETURNING id INTO other;
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, person_id, person_status, decided_by, decided_at)
  VALUES (img, mf, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1), who, 'confirmed', u, now());
  INSERT INTO face_clusters (model_id) VALUES (mf) RETURNING id INTO c;
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, cluster_id) VALUES
    (img2, mf, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 2), c),
    (img3, mf, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 2), c);
  PERFORM borrow_from_photos(NULL);
  INSERT INTO video_people (asset_id, person_id, source, status, decided_by, decided_at)
  VALUES (vid2, other, 'human', 'confirmed', u, now());
  DELETE FROM jobs;
  PERFORM enqueue_job('suggest_people', 'asset:' || img2, img2);
  PERFORM enqueue_job('make_playback', 'asset:' || vid, vid);
END $$;
