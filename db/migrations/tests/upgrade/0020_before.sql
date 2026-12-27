-- Runs on a database migrated up to 0019 and is committed: a photo with a GPS position and a
-- confirmed face, a video taken ten minutes later in the same folder, and an undoable change made
-- before 0020. 0020_after.sql checks them. All data is synthetic.
\ir ../helpers.sql
DO $$
DECLARE u bigint; mf bigint; f bigint; img bigint; vid bigint; who bigint; ch bigint;
BEGIN
  u := pg_temp.new_user('upgrade_member');
  mf := pg_temp.new_model('face', 'v1');
  f := pg_temp.new_folder('', 'upgrade trip');
  img := pg_temp.new_asset('upgrade photo');
  PERFORM pg_temp.new_file(img, f, 'p.jpg');
  INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
  VALUES ('video', sha256('upgrade video'::bytea), 90000000, 'video/mp4') RETURNING id INTO vid;
  PERFORM pg_temp.new_file(vid, f, 'v.mp4');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES
    (img, 'exif', '2021-03-03 12:00:00', 'second'), (vid, 'video_tags', '2021-03-03 12:10:00', 'second');
  INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (img, 'exif_gps', 31.5, 34.75, 'auto');
  INSERT INTO persons (name, created_by) VALUES ('Upgrade Person', u) RETURNING id INTO who;
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, person_id, person_status, decided_by, decided_at)
  VALUES (img, mf, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1), who, 'confirmed', u, now());
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (u, 'locations.bulk', 'asset') RETURNING id INTO ch;
  PERFORM start_change(ch, 'bulk_location');
END $$;
