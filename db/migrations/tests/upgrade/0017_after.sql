-- After 0017: every existing asset is an image, effective dates and places are as before, and the
-- old rows still pass the new checks.
\ir ../helpers.sql
BEGIN;
DO $$
DECLARE a bigint; b bigint; c bigint; ch bigint; r record;
BEGIN
  SELECT id INTO a FROM assets WHERE content_hash = sha256('upgrade a'::bytea);
  SELECT id INTO b FROM assets WHERE content_hash = sha256('upgrade b'::bytea);
  SELECT id INTO c FROM assets WHERE content_hash = sha256('upgrade c'::bytea);

  PERFORM pg_temp.ok((SELECT bool_and(asset_type = 'image') AND count(*) = 3 FROM assets), 'every asset is an image');
  PERFORM pg_temp.ok((SELECT bool_and(num_nonnulls(duration_ms, video_codec, audio_codec) = 0) FROM assets),
    'images have no video columns');
  PERFORM pg_temp.ok((SELECT orientation FROM assets WHERE id = c) = 2 AND (SELECT read_error FROM assets WHERE id = c) = 'image_too_large'
                     AND (SELECT read_error FROM assets WHERE id = b) = 'corrupt_image', 'orientation and read errors kept');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'assets'::regclass AND NOT convalidated),
    'every check of assets is validated');

  -- Effective values unchanged.
  PERFORM pg_temp.ok((SELECT taken_source = 'exif' AND taken_at = '2015-07-12 10:11:12' AND location_source = 'exif_gps' AND lat = 45
                      FROM assets WHERE id = a), 'photo a: exif date and GPS');
  PERFORM pg_temp.ok((SELECT taken_source = 'file_name' AND lat IS NULL FROM assets WHERE id = b), 'photo b: file name date, no place');
  PERFORM pg_temp.ok((SELECT taken_source = 'human' AND location_source = 'human' AND location_is_approximate FROM assets WHERE id = c),
    'photo c: a person''s date and the bulk place');
  PERFORM pg_temp.ok((SELECT count(*) FROM asset_locations) = 4 AND (SELECT count(*) FROM asset_dates) = 4, 'claims kept');

  -- The bulk place made before the upgrade can still be undone.
  SELECT id INTO ch FROM changes WHERE kind = 'bulk_location';
  UPDATE changes SET undone_at = now(), undone_by = user_id WHERE id = ch RETURNING * INTO r;
  PERFORM pg_temp.ok(r.undo_matched = 2 AND r.undo_changed = 2
                     AND (SELECT location_source = 'exif_gps' AND lat = 12 FROM assets WHERE id = c), 'undo of an old bulk place');

  -- Photos keep their AI; a new video gets none.
  PERFORM pg_temp.ok((SELECT count(*) FROM faces) = 1 AND (SELECT count(*) FROM jobs WHERE job_type = 'embed_image') = 1,
    'faces and AI jobs of photos kept');
  INSERT INTO assets (asset_type, content_hash, byte_size, mime_type) VALUES ('video', sha256('upgrade v'::bytea), 9, 'video/quicktime');
  PERFORM pg_temp.fails($q$SELECT enqueue_job('embed_image', 'asset:v', (SELECT id FROM assets WHERE asset_type = 'video'))$q$,
    '23514', 'no AI job for a new video');
END $$;
ROLLBACK;
