\ir helpers.sql
BEGIN;
DO $$
DECLARE u bigint; a bigint; b bigint; p bigint; q bigint; s bigint; batch bigint; r assets;
BEGIN
  u := pg_temp.new_user('member1');
  a := pg_temp.new_asset('a'); b := pg_temp.new_asset('b');
  INSERT INTO places (kind, name, name_he, lat, lon, geonames_id) VALUES ('city', 'Testville', U&'\05D1\05D3\05D9\05E7\05D4', 10, 20, 1)
    RETURNING id INTO p;
  INSERT INTO places (kind, name, lat, lon, created_by) VALUES ('custom', 'Synthetic farm', 11, 21, u) RETURNING id INTO q;
  PERFORM pg_temp.fails($q$INSERT INTO places (kind, name, lat, lon) VALUES ('custom', 'x', 1, 1)$q$, '23514', 'custom place needs a creator');

  -- Dates: the folder gives a day, EXIF wins over it, a person wins over both.
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (a, 'folder', '2020-05-01', 'day');
  PERFORM pg_temp.ok((SELECT taken_at = '2020-05-01' AND taken_precision = 'day' AND taken_source = 'folder' FROM assets WHERE id = a), 'folder date');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (a, 'exif', '2020-05-02 10:11:12.5', 'second');
  PERFORM pg_temp.ok((SELECT taken_source = 'exif' FROM assets WHERE id = a), 'exif beats folder');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (%s, 'folder', '2020-05-01 10:00', 'day')$q$, b),
    '23514', 'a day has no time');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (%s, 'human', '2020-05-01', 'day')$q$, b),
    '23514', 'a human date needs a person');
  INSERT INTO asset_dates (asset_id, source, taken_at, precision, status, decided_by, decided_at)
    VALUES (a, 'human', '1985-01-01', 'year', 'confirmed', u, clock_timestamp());
  SELECT * INTO r FROM assets WHERE id = a;
  PERFORM pg_temp.ok(r.taken_at = '1985-01-01' AND r.taken_source = 'human' AND r.revision = 4, 'human date wins and bumps the revision');
  UPDATE asset_dates SET taken_at = '2021-01-01' WHERE asset_id = a AND source = 'exif';
  PERFORM pg_temp.ok((SELECT taken_source = 'human' AND revision = 4 FROM assets WHERE id = a), 'a rescan does not disturb it');
  PERFORM pg_temp.fails(format('UPDATE asset_dates SET taken_at = ''1990-01-01'' WHERE asset_id = %s AND source = ''human''', a), '23001', 'human date is protected');
  PERFORM pg_temp.fails(format('DELETE FROM asset_dates WHERE asset_id = %s AND source = ''human''', a), '23001', 'human date cannot be deleted');
  UPDATE asset_dates SET status = 'retracted', decided_at = clock_timestamp() WHERE asset_id = a AND source = 'human';
  PERFORM pg_temp.ok((SELECT taken_source = 'exif' AND taken_at = '2021-01-01' FROM assets WHERE id = a), 'retracting returns to exif');
  PERFORM pg_temp.fails(format('UPDATE assets SET taken_at = now() WHERE id = %s', a), '23001', 'effective columns are read-only');
  PERFORM pg_temp.fails($q$INSERT INTO assets (content_hash, byte_size, mime_type, lat, lon) VALUES (sha256('q'), 1, 'image/jpeg', 1, 1)$q$,
    '23001', 'effective columns are read-only on insert');

  -- Locations: suggestions have no effect until a person confirms them.
  INSERT INTO asset_locations (asset_id, source, place_id, status, confidence) VALUES (a, 'nearby_photos', p, 'suggested', 0.8)
    RETURNING id INTO s;
  PERFORM pg_temp.ok((SELECT lat IS NULL AND place_id IS NULL FROM assets WHERE id = a), 'a suggestion is not used');
  PERFORM pg_temp.fails(format('UPDATE asset_locations SET status = ''confirmed'' WHERE id = %s', s), '23514', 'confirming needs a person');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, place_id, status) VALUES (%s, 'nearby_photos', %s, 'auto')$q$, b, p),
    '23514', 'a suggestion cannot be automatic');
  UPDATE asset_locations SET status = 'rejected', decided_by = u, decided_at = clock_timestamp() WHERE id = s;
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, place_id, status) VALUES (%s, 'folder_name', %s, 'suggested')$q$, a, p),
    '23505', 'a rejected place is not offered again');
  PERFORM pg_temp.fails(format('UPDATE asset_locations SET status = ''suggested'', decided_by = NULL WHERE id = %s', s), '23001', 'a rejection is protected');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (%s, 'exif_gps', 0, 0, 'auto')$q$, a), '23514', 'null island');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_locations (asset_id, source, lat, lon, status) VALUES (%s, 'exif_gps', 'NaN', 5, 'auto')$q$, a), '23514', 'NaN');

  -- GPS, then a bulk place assignment, then its undo.
  INSERT INTO asset_locations (asset_id, source, lat, lon, place_id, status) VALUES (a, 'exif_gps', 10.01, 20.01, p, 'auto');
  PERFORM pg_temp.ok((SELECT lat = 10.01 AND place_id = p AND NOT location_is_approximate FROM assets WHERE id = a), 'GPS is used');
  INSERT INTO audit_log (user_id, action, entity_type) VALUES (u, 'bulk_location', 'asset') RETURNING id INTO batch;
  INSERT INTO asset_locations (asset_id, source, place_id, status, decided_by, decided_at, batch_id)
    SELECT x, 'human', q, 'confirmed', u, clock_timestamp(), batch FROM unnest(ARRAY[a, b]) x;
  PERFORM pg_temp.ok((SELECT count(*) = 2 FROM assets WHERE place_id = q AND lat = 11 AND location_is_approximate), 'bulk assignment');
  UPDATE places SET lat = 12 WHERE id = q;
  PERFORM pg_temp.ok((SELECT count(*) = 2 FROM assets WHERE lat = 12), 'photos follow a corrected place');
  UPDATE asset_locations SET status = 'retracted', decided_at = clock_timestamp() WHERE batch_id = batch;
  PERFORM pg_temp.ok((SELECT lat = 10.01 AND location_source = 'exif_gps' FROM assets WHERE id = a), 'undo returns to GPS');
  PERFORM pg_temp.ok((SELECT num_nonnulls(lat, lon, place_id, location_source, location_is_approximate) = 0 FROM assets WHERE id = b), 'undo clears');

  -- Cascades from assets still work.
  DELETE FROM assets WHERE id = a;
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM asset_locations WHERE asset_id = a), 'cascade');
END $$;
ROLLBACK;
