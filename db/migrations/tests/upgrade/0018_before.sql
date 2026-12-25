-- Runs on a database migrated up to 0017 and is committed: a photo, a video with its poster frame
-- and metadata, and a stream link made before 0018. 0018_after.sql checks them. All data is synthetic.
\ir ../helpers.sql
DO $$
DECLARE u bigint; img bigint; vid bigint; sess bigint;
BEGIN
  u := pg_temp.new_user('upgrade_member');
  img := pg_temp.new_asset('upgrade photo');
  INSERT INTO assets (asset_type, content_hash, byte_size, mime_type, duration_ms, video_codec, audio_codec,
                      width, height, orientation, metadata_at, previews_at)
  VALUES ('video', sha256('upgrade video'::bytea), 90000000, 'video/x-msvideo', 61000, 'dvvideo', 'pcm_s16le',
          768, 576, 1, now(), now())
  RETURNING id INTO vid;
  UPDATE assets SET previews_at = now(), metadata_at = now() WHERE id = img;
  INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (sha256('upgrade session'::bytea), u, now() + interval '90 days')
  RETURNING id INTO sess;
  INSERT INTO stream_links (token_hash, session_id, asset_id, expires_at)
  VALUES (sha256('upgrade link'::bytea), sess, vid, now() + interval '6 hours');
END $$;
