-- Runs on a database migrated up to 0016 and is committed: photos as an existing library has them.
-- 0017_after.sql checks them after migration 0017. All data is synthetic.
\ir ../helpers.sql
DO $$
DECLARE u bigint; m bigint; a bigint; b bigint; c bigint; p bigint; ch bigint; mf bigint;
BEGIN
  u := pg_temp.new_user('upgrade_member');
  UPDATE sources SET path = '\\nas\family\Pics', path_key = '//nas/family/pics';
  PERFORM pg_temp.new_folder('', '2015');
  m := pg_temp.new_folder('2015', '07');
  a := pg_temp.new_asset('upgrade a');
  b := pg_temp.new_asset('upgrade b');
  c := pg_temp.new_asset('upgrade c');
  PERFORM pg_temp.new_file(a, m, 'IMG_1.JPG');
  PERFORM pg_temp.new_file(b, m, 'IMG_2.JPG');
  PERFORM pg_temp.new_file(c, m, 'IMG_3.JPG');
  UPDATE assets SET width = 4000, height = 3000, orientation = 6, read_error = NULL, previews_at = now() WHERE id = a;
  UPDATE assets SET read_error = 'corrupt_image' WHERE id = b;
  UPDATE assets SET read_error = 'image_too_large', orientation = 2 WHERE id = c;

  -- Dates: exif, file name, folder and a person's date.
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (a, 'folder', '2015-07-01', 'month');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (a, 'exif', '2015-07-12 10:11:12', 'second');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (b, 'file_name', '2015-07-13 09:00:00', 'second');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision, status, decided_by, decided_at)
  VALUES (c, 'human', '2014-01-01', 'year', 'confirmed', u, now());

  -- Places: GPS, a suggestion with evidence, and a bulk place not undone yet.
  INSERT INTO places (kind, name, lat, lon, geonames_id) VALUES ('city', 'Testville', 10, 20, 1) RETURNING id INTO p;
  INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (a, 'exif_gps', 45, 9, 'auto');
  INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
  VALUES (b, 'nearby_photos', p, 'suggested', jsonb_build_object('asset_ids', jsonb_build_array(a)));
  INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (c, 'exif_gps', 12, 22, 'auto');
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (u, 'places.bulk', 'asset') RETURNING id INTO ch;
  PERFORM start_change(ch, 'bulk_location');
  UPDATE asset_locations SET status = 'rejected', decided_by = u, decided_at = now(), batch_id = ch
  WHERE asset_id = c AND source = 'exif_gps';
  INSERT INTO asset_locations (asset_id, source, place_id, status, decided_by, decided_at, batch_id)
  VALUES (c, 'human', p, 'confirmed', u, now(), ch);

  -- AI results and jobs of photos.
  INSERT INTO ai_models (kind, name, version) VALUES ('face', 'synthetic', 'v1') RETURNING id INTO mf;
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding)
  VALUES (a, mf, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1));
  PERFORM enqueue_job('embed_image', 'asset:' || a, a);
END $$;
