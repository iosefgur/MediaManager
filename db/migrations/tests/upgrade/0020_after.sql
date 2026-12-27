-- After 0020: nothing is guessed until the job runs; the backfill (borrow_from_photos for every
-- video) then finds the person and the place; old changes can still be undone; every check is valid.
\ir ../helpers.sql
BEGIN;
DO $$
DECLARE img bigint; vid bigint; who bigint; r record;
BEGIN
  SELECT id INTO img FROM assets WHERE content_hash = sha256('upgrade photo'::bytea);
  SELECT id INTO vid FROM assets WHERE content_hash = sha256('upgrade video'::bytea);
  SELECT id INTO who FROM persons WHERE name = 'Upgrade Person';

  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM video_people), 'no guesses before the job runs');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM pg_constraint
                                 WHERE conrelid IN ('video_people'::regclass, 'asset_locations'::regclass,
                                                    'changes'::regclass, 'jobs'::regclass)
                                   AND NOT convalidated), 'every check is validated');
  PERFORM pg_temp.ok((SELECT location_source = 'exif_gps' AND NOT location_is_approximate FROM assets WHERE id = img),
    'the photo keeps its own position');
  PERFORM pg_temp.ok((SELECT lat IS NULL FROM assets WHERE id = vid), 'the video has no place yet');

  -- The backfill: the NAS runner queues 'library' at start; the job runs the rule for every video.
  PERFORM pg_temp.ok(enqueue_job('borrow_from_photos', 'library') IS NOT NULL, 'the backfill can be queued');
  PERFORM pg_temp.ok((SELECT count(*) FROM borrow_from_photos()) = 2, 'it adds one person and one place');
  PERFORM pg_temp.ok((SELECT status = 'probable' AND photo_count = 1 AND evidence_asset_ids = ARRAY[img]
                      FROM video_people WHERE asset_id = vid AND person_id = who), 'the person is probably in the video');
  PERFORM pg_temp.ok((SELECT location_source = 'same_folder_photos' AND location_is_approximate AND lat = 31.5 AND lon = 34.75
                      FROM assets WHERE id = vid), 'the video borrows the photo''s place, approximate');

  UPDATE changes SET undone_at = now(), undone_by = (SELECT user_id FROM changes LIMIT 1)
  WHERE kind = 'bulk_location' RETURNING undo_matched, undo_changed INTO r;
  PERFORM pg_temp.ok(r.undo_matched = 0 AND r.undo_changed = 0, 'a change from before 0020 is still undone');
END $$;
ROLLBACK;
