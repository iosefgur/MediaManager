-- Playing videos inside the app (docs/architecture.md "Videos", "Playing in the app"; decided by the
-- user on 2026-12-24). The app's web view cannot play most videos of the library (DV and older AVI
-- codecs, MPEG-1), so the NAS runner makes one playback copy of each video with ffmpeg: H.264 and AAC
-- in MP4, stored like the previews under <data_dir>/playback on the server's own disk, never in a
-- source. The app plays the copy through a stream link of kind 'playback'; the outside player keeps
-- reading the original through a link of kind 'original'.

-- ---------------------------------------------------------------- assets

-- playback_at: when the copy was made (like previews_at). playback_error: why it cannot be made
-- (cannot_convert: ffmpeg failed on a readable file; timed_out: it took longer than the limit).
-- Neither set: the copy is still to be made. Images have neither.
ALTER TABLE assets
  ADD COLUMN playback_at    timestamptz,
  ADD COLUMN playback_error text CHECK (playback_error IN ('cannot_convert', 'timed_out'));
ALTER TABLE assets ADD CONSTRAINT assets_playback_check CHECK (
  (asset_type = 'video' OR num_nonnulls(playback_at, playback_error) = 0)
  AND num_nonnulls(playback_at, playback_error) <= 1);

-- ---------------------------------------------------------------- the job

-- One ffmpeg run per video, taking minutes. The NAS runner runs make_playback in a lane of its own,
-- one at a time, so a copy never holds up moves, scans or previews; the priority only orders it
-- among other jobs if a runner claims them together. The job heartbeats while ffmpeg runs.
INSERT INTO job_types VALUES ('make_playback', 'nas', 5, 3, 300);

-- Safety net like image_only (0017): a playback copy is made only for a video.
CREATE FUNCTION video_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT mm_is_video(NEW.asset_id) THEN
    RAISE EXCEPTION '% are only made for videos (asset %)', TG_ARGV[0], NEW.asset_id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER jobs_video_only BEFORE INSERT ON jobs
  FOR EACH ROW WHEN (NEW.job_type = 'make_playback') EXECUTE FUNCTION video_only('playback copies');

-- ---------------------------------------------------------------- stream links

-- original: the video file, for the outside player (as in 0017). playback: the playback copy, for
-- the app's own player, which reaches it through the app shell. Existing links are 'original'.
ALTER TABLE stream_links
  ADD COLUMN kind text NOT NULL DEFAULT 'original' CHECK (kind IN ('original', 'playback'));
