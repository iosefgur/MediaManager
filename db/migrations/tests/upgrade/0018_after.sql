-- After 0018: every asset has no playback state (videos wait for their copy), an existing link is a
-- link to the original, and the new checks are validated.
\ir ../helpers.sql
BEGIN;
DO $$
DECLARE img bigint; vid bigint;
BEGIN
  SELECT id INTO img FROM assets WHERE content_hash = sha256('upgrade photo'::bytea);
  SELECT id INTO vid FROM assets WHERE content_hash = sha256('upgrade video'::bytea);

  PERFORM pg_temp.ok((SELECT bool_and(playback_at IS NULL AND playback_error IS NULL) AND count(*) = 2 FROM assets),
    'no asset has a playback copy yet');
  PERFORM pg_temp.ok((SELECT previews_at IS NOT NULL AND metadata_at IS NOT NULL AND duration_ms = 61000 FROM assets WHERE id = vid),
    'the video keeps its poster frame and metadata');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid IN ('assets'::regclass, 'stream_links'::regclass)
                                 AND NOT convalidated), 'every check of assets and stream_links is validated');
  PERFORM pg_temp.ok((SELECT kind FROM stream_links) = 'original', 'the old link plays the original');

  -- The backfill: the start-up heal queues the copy for the old video, and only for it.
  PERFORM enqueue_job('make_playback', 'asset:' || a.id, a.id)
  FROM assets a WHERE a.asset_type = 'video' AND a.playback_at IS NULL AND a.playback_error IS NULL;
  PERFORM pg_temp.ok((SELECT count(*) FROM jobs WHERE job_type = 'make_playback' AND asset_id = vid) = 1
                     AND NOT EXISTS (SELECT 1 FROM jobs WHERE job_type = 'make_playback' AND asset_id = img),
    'the old video can be queued');
  UPDATE assets SET playback_at = now() WHERE id = vid;
END $$;
ROLLBACK;
