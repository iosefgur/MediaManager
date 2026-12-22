-- Videos (docs/architecture.md "Videos"). Videos are imported in every source next to photos, with
-- the same identity (BLAKE3 of the whole file), the same hidden `[Originals]` rules, and the same
-- tags, dates, places, ratings, favourites, sets and family descriptions. They get no AI: no faces,
-- no search embedding, no AI description or tags, no people suggestions, no questions to the AI.
-- Tiles and the viewer show a poster frame; the app plays the file in an outside player through a
-- short-lived stream link (stream_links).

-- ---------------------------------------------------------------- assets

ALTER TABLE assets DROP CONSTRAINT assets_asset_type_check;
ALTER TABLE assets ADD CONSTRAINT assets_asset_type_check CHECK (asset_type IN ('image', 'video'));

-- Read by extract_metadata with ffprobe, videos only. width and height stay "as displayed": for a
-- video recorded on its side they are swapped, and orientation holds the turn as the EXIF value for
-- the same turn (1 none, 6 a quarter clockwise, 3 half, 8 a quarter anticlockwise).
ALTER TABLE assets
  ADD COLUMN duration_ms integer CHECK (duration_ms > 0),
  ADD COLUMN video_codec text CHECK (video_codec <> '' AND char_length(video_codec) <= 50),
  ADD COLUMN audio_codec text CHECK (audio_codec <> '' AND char_length(audio_codec) <= 50);
ALTER TABLE assets ADD CONSTRAINT assets_video_columns_check
  CHECK (asset_type = 'video' OR num_nonnulls(duration_ms, video_codec, audio_codec) = 0);
ALTER TABLE assets ADD CONSTRAINT assets_video_orientation_check
  CHECK (asset_type = 'image' OR orientation IN (1, 3, 6, 8));
-- The type comes from the extension of the first file (docs/architecture.md "Videos").
ALTER TABLE assets ADD CONSTRAINT assets_mime_kind_check
  CHECK ((asset_type = 'video') = (mime_type LIKE 'video/%'));

-- corrupt_video: no poster frame can be made (or ffprobe finds no video stream). The image codes
-- stay for images.
ALTER TABLE assets DROP CONSTRAINT assets_read_error_check;
ALTER TABLE assets ADD CONSTRAINT assets_read_error_check CHECK (
  CASE asset_type WHEN 'video' THEN read_error = 'corrupt_video'
                  ELSE read_error IN ('corrupt_image', 'image_too_large') END);

-- The content of an asset never changes, so neither does its type. Code that keeps videos away from
-- AI may therefore check the type once, when a row is written.
CREATE FUNCTION assets_type_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'the type of asset % never changes', OLD.id USING ERRCODE = 'restrict_violation';
END $$;
CREATE TRIGGER assets_type_fixed BEFORE UPDATE OF asset_type ON assets
  FOR EACH ROW WHEN (NEW.asset_type IS DISTINCT FROM OLD.asset_type) EXECUTE FUNCTION assets_type_fixed();

-- The filter media_kind 'video' pages through a few videos among many photos.
CREATE INDEX assets_video_timeline ON assets (taken_at DESC NULLS LAST, id DESC) WHERE asset_type = 'video';

-- ---------------------------------------------------------------- no AI for videos

CREATE FUNCTION mm_is_video(p_asset bigint) RETURNS boolean LANGUAGE sql STABLE
  AS $$ SELECT EXISTS (SELECT 1 FROM assets WHERE id = p_asset AND asset_type = 'video') $$;

-- Safety net, like the *_protect triggers: code must leave videos out itself (requeue,
-- reprocessAssets, make_previews, the AI result store); a slip aborts the transaction.
CREATE FUNCTION image_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF mm_is_video(NEW.asset_id) THEN
    RAISE EXCEPTION '% are not made for videos (asset %)', TG_ARGV[0], NEW.asset_id
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER faces_image_only BEFORE INSERT OR UPDATE OF asset_id ON faces
  FOR EACH ROW EXECUTE FUNCTION image_only('faces');
CREATE TRIGGER asset_embeddings_image_only BEFORE INSERT OR UPDATE OF asset_id ON asset_embeddings
  FOR EACH ROW EXECUTE FUNCTION image_only('search embeddings');
CREATE TRIGGER asset_descriptions_image_only BEFORE INSERT OR UPDATE OF asset_id, source ON asset_descriptions
  FOR EACH ROW WHEN (NEW.source = 'ai') EXECUTE FUNCTION image_only('AI descriptions');
CREATE TRIGGER asset_tags_image_only BEFORE INSERT ON asset_tags
  FOR EACH ROW WHEN (NEW.source = 'ai') EXECUTE FUNCTION image_only('AI tags');
-- suggest_people with person:<id> has no asset_id and is not affected.
CREATE TRIGGER jobs_image_only BEFORE INSERT ON jobs
  FOR EACH ROW WHEN (NEW.asset_id IS NOT NULL AND NEW.job_type IN
    ('detect_faces', 'embed_image', 'describe_image', 'suggest_people', 'answer_question'))
  EXECUTE FUNCTION image_only('AI jobs');

-- ---------------------------------------------------------------- dates and places from videos

-- video_tags: the creation time in the video file (QuickTime, MP4 or Matroska tags), turned into
-- local wall-clock time. video_gps: the position in the file (QuickTime/MP4 ISO 6709 location).
-- They work like exif and exif_gps.
ALTER TABLE asset_dates DROP CONSTRAINT asset_dates_source_check;
ALTER TABLE asset_dates ADD CONSTRAINT asset_dates_source_check
  CHECK (source IN ('exif', 'video_tags', 'xmp', 'file_name', 'folder', 'human'));

ALTER TABLE asset_locations DROP CONSTRAINT asset_locations_source_check;
ALTER TABLE asset_locations ADD CONSTRAINT asset_locations_source_check
  CHECK (source IN ('exif_gps', 'video_gps', 'xmp', 'nearby_photos', 'folder_name', 'human'));
-- The unnamed check of 0004 that ties the status to the source: replaced by a named one.
DO $$
DECLARE c text;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
           WHERE conrelid = 'asset_locations'::regclass AND contype = 'c'
             AND pg_get_constraintdef(oid) LIKE '%CASE%exif_gps%' LOOP
    EXECUTE format('ALTER TABLE asset_locations DROP CONSTRAINT %I', c);
  END LOOP;
END $$;
ALTER TABLE asset_locations ADD CONSTRAINT asset_locations_source_status_check CHECK (
  CASE WHEN source IN ('exif_gps', 'video_gps', 'xmp') THEN status IN ('auto', 'rejected')
       WHEN source = 'human' THEN status IN ('confirmed', 'retracted')
       ELSE place_id IS NOT NULL AND status IN ('suggested', 'confirmed', 'rejected') END);
-- An ON CONFLICT ... WHERE source IN ('exif_gps', 'xmp') written for 0004 still finds this index.
DROP INDEX asset_locations_one_per_file_source;
CREATE UNIQUE INDEX asset_locations_one_per_file_source ON asset_locations (asset_id, source)
  WHERE source IN ('exif_gps', 'video_gps', 'xmp');

-- As in 0004, with the video sources next to their photo counterparts.
CREATE OR REPLACE FUNCTION apply_asset_date() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_asset bigint := CASE WHEN TG_OP = 'DELETE' THEN OLD.asset_id ELSE NEW.asset_id END;
        d asset_dates;
BEGIN
  SELECT * INTO d FROM asset_dates WHERE asset_id = v_asset AND status <> 'retracted'
  ORDER BY (status = 'confirmed') DESC, decided_at DESC NULLS LAST,
           array_position(ARRAY['exif', 'video_tags', 'xmp', 'file_name', 'folder'], source), id DESC
  LIMIT 1;
  UPDATE assets SET taken_at = d.taken_at, taken_precision = d.precision, taken_source = d.source,
                    revision = revision + 1
  WHERE id = v_asset
    AND (taken_at, taken_precision, taken_source) IS DISTINCT FROM (d.taken_at, d.precision, d.source);
  RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION apply_asset_location() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_asset bigint := CASE WHEN TG_OP = 'DELETE' THEN OLD.asset_id ELSE NEW.asset_id END;
        l asset_locations; v_lat double precision; v_lon double precision; v_approx boolean;
BEGIN
  SELECT * INTO l FROM asset_locations WHERE asset_id = v_asset AND status IN ('confirmed', 'auto')
  ORDER BY (status = 'confirmed') DESC, decided_at DESC NULLS LAST,
           array_position(ARRAY['exif_gps', 'video_gps', 'xmp'], source), id DESC
  LIMIT 1;
  IF FOUND THEN
    v_lat := l.lat; v_lon := l.lon; v_approx := l.lat IS NULL;
    IF v_approx THEN
      SELECT p.lat, p.lon INTO v_lat, v_lon FROM places p WHERE p.id = l.place_id;
    END IF;
  END IF;
  UPDATE assets SET lat = v_lat, lon = v_lon, location_is_approximate = v_approx,
                    place_id = l.place_id, location_source = l.source, revision = revision + 1
  WHERE id = v_asset
    AND (lat, lon, location_is_approximate, place_id, location_source)
        IS DISTINCT FROM (v_lat, v_lon, v_approx, l.place_id, l.source);
  RETURN NULL;
END $$;

-- ---------------------------------------------------------------- stream links

-- A link an outside player (VLC) opens without the app's Authorization header:
-- /api/v1/stream/<token>/<file name>. Only the SHA-256 of the random token is stored. A link belongs
-- to the session that made it, so signing out, a password change, disabling the user or the end of
-- the session removes it (cascade); the API also checks at every request that the link has not
-- expired, the user is active and the video is still visible. Links last 6 hours; expired rows are
-- deleted by the daily clean-up.
CREATE TABLE stream_links (
  token_hash  bytea PRIMARY KEY CHECK (octet_length(token_hash) = 32),
  session_id  bigint NOT NULL REFERENCES sessions ON DELETE CASCADE,
  asset_id    bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  created_at  timestamptz NOT NULL DEFAULT now(),
  expires_at  timestamptz NOT NULL,
  CHECK (expires_at > created_at AND expires_at <= created_at + interval '24 hours')
);
CREATE INDEX stream_links_session ON stream_links (session_id);
CREATE INDEX stream_links_asset ON stream_links (asset_id);
CREATE INDEX stream_links_expires ON stream_links (expires_at);

CREATE FUNCTION stream_links_video() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT mm_is_video(NEW.asset_id) THEN
    RAISE EXCEPTION 'asset % is not a video', NEW.asset_id USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER stream_links_video BEFORE INSERT OR UPDATE OF asset_id ON stream_links
  FOR EACH ROW EXECUTE FUNCTION stream_links_video();

-- ---------------------------------------------------------------- undo of a bulk place

-- As in 0010; undoing bulkSetLocation also brings back a video's own GPS position it rejected.
CREATE OR REPLACE FUNCTION undo_change() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE m integer := 0; c integer := 0; n integer;
BEGIN
  IF OLD.undone_at IS NOT NULL OR NEW.undone_at IS NULL THEN
    RAISE EXCEPTION 'a change can only be marked undone, once (%)', OLD.id USING ERRCODE = 'restrict_violation';
  END IF;
  CASE NEW.kind
  WHEN 'asset_tags' THEN
    PERFORM 1 FROM asset_tags t JOIN asset_tag_changes j USING (asset_id, tag_id)
    WHERE j.change_id = NEW.id ORDER BY t.asset_id, t.tag_id FOR UPDATE OF t;
    SELECT count(*) INTO m FROM asset_tag_changes WHERE change_id = NEW.id;
    DELETE FROM asset_tags t USING asset_tag_changes j
    WHERE j.change_id = NEW.id AND j.before IS NULL AND j.after IS NOT NULL
      AND t.asset_id = j.asset_id AND t.tag_id = j.tag_id
      AND t IS NOT DISTINCT FROM jsonb_populate_record(NULL::asset_tags, j.after);
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    UPDATE asset_tags t
    SET source = b.source, status = b.status, model_id = b.model_id, confidence = b.confidence,
        decided_by = b.decided_by, decided_at = b.decided_at, created_at = b.created_at
    FROM asset_tag_changes j, jsonb_populate_record(NULL::asset_tags, j.before) b
    WHERE j.change_id = NEW.id AND j.before IS NOT NULL AND j.after IS NOT NULL
      AND t.asset_id = j.asset_id AND t.tag_id = j.tag_id
      AND t IS NOT DISTINCT FROM jsonb_populate_record(NULL::asset_tags, j.after);
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    INSERT INTO asset_tags
    SELECT b.* FROM asset_tag_changes j, jsonb_populate_record(NULL::asset_tags, j.before) b
    WHERE j.change_id = NEW.id AND j.before IS NOT NULL AND j.after IS NULL
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
  WHEN 'set_items' THEN
    PERFORM 1 FROM set_items t JOIN set_item_changes j USING (set_id, asset_id)
    WHERE j.change_id = NEW.id ORDER BY t.set_id, t.asset_id FOR UPDATE OF t;
    SELECT count(*) INTO m FROM set_item_changes WHERE change_id = NEW.id;
    DELETE FROM set_items t USING set_item_changes j
    WHERE j.change_id = NEW.id AND j.before IS NULL AND j.after IS NOT NULL
      AND t.set_id = j.set_id AND t.asset_id = j.asset_id
      AND t IS NOT DISTINCT FROM jsonb_populate_record(NULL::set_items, j.after);
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    UPDATE set_items t SET position = b.position, added_by = b.added_by, added_at = b.added_at
    FROM set_item_changes j, jsonb_populate_record(NULL::set_items, j.before) b
    WHERE j.change_id = NEW.id AND j.before IS NOT NULL AND j.after IS NOT NULL
      AND t.set_id = j.set_id AND t.asset_id = j.asset_id
      AND t IS NOT DISTINCT FROM jsonb_populate_record(NULL::set_items, j.after);
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    INSERT INTO set_items
    SELECT b.* FROM set_item_changes j, jsonb_populate_record(NULL::set_items, j.before) b
    WHERE j.change_id = NEW.id AND j.before IS NOT NULL AND j.after IS NULL
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
  WHEN 'bulk_location' THEN
    -- The bulk change only inserts human rows and rejects GPS rows, all with its batch_id.
    SELECT count(*) INTO m FROM asset_locations WHERE batch_id = NEW.id;
    UPDATE asset_locations SET status = 'retracted', decided_at = now()
    WHERE batch_id = NEW.id AND source = 'human' AND status = 'confirmed';
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    UPDATE asset_locations SET status = 'auto', decided_by = NULL, decided_at = NULL
    WHERE batch_id = NEW.id AND source IN ('exif_gps', 'video_gps', 'xmp') AND status = 'rejected';
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
  WHEN 'set_delete' THEN
    m := 1;
    UPDATE sets SET deleted_at = NULL, deleted_by = NULL WHERE id = NEW.entity_id AND deleted_at IS NOT NULL;
    GET DIAGNOSTICS c = ROW_COUNT;
  WHEN 'saved_view_delete' THEN
    m := 1;
    UPDATE saved_views SET deleted_at = NULL, deleted_by = NULL WHERE id = NEW.entity_id AND deleted_at IS NOT NULL;
    GET DIAGNOSTICS c = ROW_COUNT;
  END CASE;
  NEW.undo_matched := m;
  NEW.undo_changed := c;
  RETURN NEW;
END $$;
