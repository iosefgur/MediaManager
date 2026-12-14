\ir helpers.sql
BEGIN;
DO $$
DECLARE u bigint; a bigint; b bigint; y bigint; f bigint; p bigint; op bigint;
BEGIN
  u := pg_temp.new_user('member1');
  a := pg_temp.new_asset('a'); b := pg_temp.new_asset('b');

  -- Photos that cannot be shown.
  UPDATE assets SET read_error = 'corrupt_image' WHERE id = a;
  PERFORM pg_temp.ok((SELECT read_error = 'corrupt_image' AND revision = 1 FROM assets WHERE id = a), 'read_error does not bump the revision');
  UPDATE assets SET read_error = 'image_too_large' WHERE id = b;
  PERFORM pg_temp.fails(format('UPDATE assets SET read_error = ''unreadable'' WHERE id = %s', a), '23514', 'only known read errors');
  UPDATE assets SET read_error = NULL, previews_at = now() WHERE id = a;

  -- Evidence of place suggestions.
  INSERT INTO places (kind, name, lat, lon, geonames_id) VALUES ('city', 'Testville', 10, 20, 1) RETURNING id INTO p;
  INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
    VALUES (a, 'nearby_photos', p, 'suggested', jsonb_build_object('asset_ids', jsonb_build_array(b)));
  INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
    VALUES (b, 'folder_name', p, 'suggested', '{"folder_id": 1, "asset_ids": [], "note": "ignored"}');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, lat, lon, status, evidence)
    VALUES (%s, 'exif_gps', 1, 1, 'auto', '{}')$q$, a), '23514', 'evidence only on suggestions');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
    VALUES (%s, 'nearby_photos', %s, 'suggested', '[1, 2]')$q$, b, p), '23514', 'evidence is an object');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
    VALUES (%s, 'nearby_photos', %s, 'suggested', '{"asset_ids": 5}')$q$, b, p), '23514', 'asset_ids is an array');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
    VALUES (%s, 'nearby_photos', %s, 'suggested', '{"asset_ids": ["5"]}')$q$, b, p), '23514', 'asset_ids holds numbers');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
    VALUES (%s, 'nearby_photos', %s, 'suggested', '{"asset_ids": [1.5]}')$q$, b, p), '23514', 'asset_ids holds whole numbers');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
    VALUES (%s, 'nearby_photos', %s, 'suggested', '{"asset_ids": [0]}')$q$, b, p), '23514', 'asset_ids are IDs');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
    VALUES (%s, 'nearby_photos', %s, 'suggested', '{"asset_ids": [1,2,3,4,5,6,7,8,9,10,11]}')$q$, b, p), '23514', 'at most 10 asset_ids');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
    VALUES (%s, 'nearby_photos', %s, 'suggested', '{"folder_id": "7"}')$q$, b, p), '23514', 'folder_id is a number');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, place_id, status, evidence)
    VALUES (%s, 'nearby_photos', %s, 'suggested', '{"asset_ids": null}')$q$, b, p), '23514', 'omit a key instead of null');

  -- Codes of failed file operations.
  y := pg_temp.new_folder('', '2021');
  f := pg_temp.new_file(a, y, 'IMG_1.JPG');
  INSERT INTO fs_operations (operation, asset_file_id, source_path, dest_path, content_hash, requested_by)
  VALUES ('move_file', f, '2021/IMG_1.JPG', '2021/IMG_2.JPG', sha256('a'), u) RETURNING id INTO op;
  PERFORM pg_temp.fails(format('UPDATE fs_operations SET status = ''failed'', error_code = ''oops'', finished_at = now() WHERE id = %s', op),
    '23514', 'only known error codes');
  UPDATE fs_operations SET status = 'failed', error_code = 'source_changed', finished_at = now() WHERE id = op;
END $$;
ROLLBACK;
