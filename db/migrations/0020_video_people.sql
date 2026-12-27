-- People in videos, and a place for videos, from photos taken close in time in the same folder
-- (docs/architecture.md "People in videos"; decided by the user on 2026-12-25).
--
-- Videos still get no faces, embeddings or AI (0017). Instead, for each video the NAS runner looks at
-- the visible photos with a file in the same folder as a visible file of the video, taken within 30
-- minutes of it (both with a time of day). Every person confirmed on those photos becomes a probable
-- person of the video; members confirm or remove each one, or add a person by hand (video_people).
-- A video borrows the place of those photos when they agree, as a location claim of its own source
-- (same_folder_photos), the lowest of all and always approximate. Everything is pure SQL on data the
-- database already has: borrow_from_photos() does it, called by the job of the same name. Nothing is
-- written to files.

-- ---------------------------------------------------------------- people in videos

-- One row per video and person.
--   probable   the rule found the person on nearby photos; nobody decided yet (decided_by null).
--              The rule adds, updates and deletes only these rows.
--   confirmed  a member said yes, or added the person by hand (source human).
--   removed    a member said no. Kept, so the rule never suggests the person for this video again.
-- source: who first added the row. photo_count and evidence_asset_ids (up to 10 photos, closest in
-- time first) describe the nearby photos as the rule last saw them; a decision freezes them.
CREATE TABLE video_people (
  asset_id            bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  person_id           bigint NOT NULL REFERENCES persons ON DELETE CASCADE,
  source              text NOT NULL CHECK (source IN ('same_folder_photos', 'human')),
  status              text NOT NULL CHECK (status IN ('probable', 'confirmed', 'removed')),
  photo_count         integer NOT NULL DEFAULT 0 CHECK (photo_count >= 0),
  evidence_asset_ids  bigint[] NOT NULL DEFAULT '{}'
                      CHECK (cardinality(evidence_asset_ids) <= 10 AND array_position(evidence_asset_ids, NULL) IS NULL
                             AND 0 < ALL (evidence_asset_ids)),
  decided_by          bigint REFERENCES users,
  decided_at          timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (asset_id, person_id),
  CONSTRAINT video_people_decided_check CHECK ((status = 'probable') = (decided_by IS NULL)),
  CONSTRAINT video_people_decided_at_check CHECK (decided_by IS NULL OR decided_at IS NOT NULL),
  CONSTRAINT video_people_human_check CHECK (source = 'same_folder_photos' OR status <> 'probable'),
  CONSTRAINT video_people_probable_check CHECK (status <> 'probable' OR photo_count >= 1)
);
-- The People list and the person filters read a person's videos; removed rows count nowhere.
CREATE INDEX video_people_person ON video_people (person_id, asset_id) WHERE status <> 'removed';

-- Only videos, and never a merged person (merge_persons moves the rows to the surviving person).
CREATE FUNCTION video_people_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT mm_is_video(NEW.asset_id) THEN
    RAISE EXCEPTION 'people from nearby photos are only for videos (asset %)', NEW.asset_id
      USING ERRCODE = 'check_violation';
  END IF;
  IF EXISTS (SELECT 1 FROM persons WHERE id = NEW.person_id AND merged_into_id IS NOT NULL) THEN
    RAISE EXCEPTION 'person % was merged into another person', NEW.person_id USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER video_people_check BEFORE INSERT OR UPDATE OF asset_id, person_id ON video_people
  FOR EACH ROW EXECUTE FUNCTION video_people_check();

-- Invariant 5, as for faces: a decided row changes only with a new decided_at.
CREATE TRIGGER video_people_protect BEFORE UPDATE ON video_people
  FOR EACH ROW WHEN (pg_trigger_depth() = 0)
  EXECUTE FUNCTION protect_human_decision('person_id', 'status', 'decided_by');

-- A decided row is deleted only
--   * with its person (deletePerson cascades): a removal goes with the person, like face_rejections;
--     a confirmation stops it (the API answers 409 person_in_use first);
--   * by merge_persons, when the surviving person already has a row for the video (the source
--     person is marked merged first);
--   * from inside a trigger: an undo (undo_change) or a cascade from assets.
CREATE FUNCTION video_people_keep_decisions() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM persons WHERE id = OLD.person_id) THEN
    IF OLD.status = 'confirmed' THEN
      RAISE EXCEPTION 'person % is confirmed in video %', OLD.person_id, OLD.asset_id
        USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN OLD;
  END IF;
  IF pg_trigger_depth() > 1
     OR EXISTS (SELECT 1 FROM persons WHERE id = OLD.person_id AND merged_into_id IS NOT NULL) THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'cannot delete a human decision in video_people' USING ERRCODE = 'restrict_violation';
END $$;
CREATE TRIGGER video_people_keep_decisions BEFORE DELETE ON video_people
  FOR EACH ROW WHEN (OLD.decided_by IS NOT NULL) EXECUTE FUNCTION video_people_keep_decisions();

-- ---------------------------------------------------------------- undo (bulkSetVideoPeople)

ALTER TABLE changes DROP CONSTRAINT changes_kind_check;
ALTER TABLE changes ADD CONSTRAINT changes_kind_check
  CHECK (kind IN ('asset_tags', 'set_items', 'bulk_location', 'set_delete', 'saved_view_delete', 'video_people'));

-- As asset_tag_changes (0010): the row before and after, for each row the change really changed.
CREATE TABLE video_person_changes (
  change_id  bigint NOT NULL REFERENCES changes ON DELETE CASCADE,
  asset_id   bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  person_id  bigint NOT NULL,                  -- no foreign key: a deleted person's rows stay journalled
  before     jsonb,
  after      jsonb,
  PRIMARY KEY (change_id, asset_id, person_id)
);

-- As in 0010, with video_people.
CREATE OR REPLACE FUNCTION journal_row() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_change bigint := current_setting('mm.change_id')::bigint;
        v_old jsonb; v_new jsonb; v_key jsonb;
BEGIN
  IF TG_OP = 'UPDATE' AND OLD IS NOT DISTINCT FROM NEW THEN
    RETURN NULL;
  END IF;
  IF TG_OP <> 'INSERT' THEN v_old := to_jsonb(OLD); END IF;
  IF TG_OP <> 'DELETE' THEN v_new := to_jsonb(NEW); END IF;
  v_key := coalesce(v_new, v_old);
  IF TG_TABLE_NAME = 'asset_tags' THEN
    INSERT INTO asset_tag_changes (change_id, asset_id, tag_id, before, after)
    VALUES (v_change, (v_key ->> 'asset_id')::bigint, (v_key ->> 'tag_id')::bigint, v_old, v_new)
    ON CONFLICT (change_id, asset_id, tag_id) DO UPDATE SET after = EXCLUDED.after;
  ELSIF TG_TABLE_NAME = 'set_items' THEN
    INSERT INTO set_item_changes (change_id, set_id, asset_id, before, after)
    VALUES (v_change, (v_key ->> 'set_id')::bigint, (v_key ->> 'asset_id')::bigint, v_old, v_new)
    ON CONFLICT (change_id, set_id, asset_id) DO UPDATE SET after = EXCLUDED.after;
  ELSE
    INSERT INTO video_person_changes (change_id, asset_id, person_id, before, after)
    VALUES (v_change, (v_key ->> 'asset_id')::bigint, (v_key ->> 'person_id')::bigint, v_old, v_new)
    ON CONFLICT (change_id, asset_id, person_id) DO UPDATE SET after = EXCLUDED.after;
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER video_people_journal AFTER INSERT OR UPDATE OR DELETE ON video_people
  FOR EACH ROW WHEN (pg_trigger_depth() = 0 AND coalesce(current_setting('mm.change_id', true), '') <> '')
  EXECUTE FUNCTION journal_row();

-- As in 0017, plus video_people. After putting rows back, the videos are queued for the rule, because
-- a guess that comes back may be out of date. bulk_location also gives back a borrowed place it rejected.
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
  WHEN 'video_people' THEN
    PERFORM 1 FROM video_people t JOIN video_person_changes j USING (asset_id, person_id)
    WHERE j.change_id = NEW.id ORDER BY t.asset_id, t.person_id FOR UPDATE OF t;
    SELECT count(*) INTO m FROM video_person_changes WHERE change_id = NEW.id;
    DELETE FROM video_people t USING video_person_changes j
    WHERE j.change_id = NEW.id AND j.before IS NULL AND j.after IS NOT NULL
      AND t.asset_id = j.asset_id AND t.person_id = j.person_id
      AND t IS NOT DISTINCT FROM jsonb_populate_record(NULL::video_people, j.after);
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    UPDATE video_people t
    SET source = b.source, status = b.status, photo_count = b.photo_count,
        evidence_asset_ids = b.evidence_asset_ids, decided_by = b.decided_by, decided_at = b.decided_at,
        created_at = b.created_at
    FROM video_person_changes j, jsonb_populate_record(NULL::video_people, j.before) b
    WHERE j.change_id = NEW.id AND j.before IS NOT NULL AND j.after IS NOT NULL
      AND t.asset_id = j.asset_id AND t.person_id = j.person_id
      AND t IS NOT DISTINCT FROM jsonb_populate_record(NULL::video_people, j.after);
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    -- Decisions never delete a row; this only completes the pattern. A person merged or deleted
    -- since is left out.
    INSERT INTO video_people
    SELECT b.* FROM video_person_changes j, jsonb_populate_record(NULL::video_people, j.before) b
    WHERE j.change_id = NEW.id AND j.before IS NOT NULL AND j.after IS NULL
      AND EXISTS (SELECT 1 FROM persons p WHERE p.id = b.person_id AND p.merged_into_id IS NULL)
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    PERFORM enqueue_job('borrow_from_photos', 'asset:' || s.asset_id, s.asset_id)
    FROM (SELECT DISTINCT j.asset_id FROM video_person_changes j WHERE j.change_id = NEW.id) s
    WHERE mm_is_video(s.asset_id);
  WHEN 'bulk_location' THEN
    -- The bulk change only inserts human rows and rejects automatic rows (GPS, and since 0020 a
    -- place borrowed from nearby photos), all with its batch_id.
    SELECT count(*) INTO m FROM asset_locations WHERE batch_id = NEW.id;
    UPDATE asset_locations SET status = 'retracted', decided_at = now()
    WHERE batch_id = NEW.id AND source = 'human' AND status = 'confirmed';
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    UPDATE asset_locations SET status = 'auto', decided_by = NULL, decided_at = NULL
    WHERE batch_id = NEW.id AND source IN ('exif_gps', 'video_gps', 'xmp', 'same_folder_photos') AND status = 'rejected';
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

-- ---------------------------------------------------------------- merging people

-- As in 0006, with two changes: the people are marked merged first (so faces_queue_borrow can tell a
-- merge from a new name), and the videos' people move to the surviving person. Of two rows for one
-- video, the stronger decision wins: confirmed, then removed, then probable; on a tie the surviving
-- person's row stays.
CREATE OR REPLACE FUNCTION merge_persons(p_source bigint, p_target bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  PERFORM 1 FROM persons WHERE id IN (p_source, p_target) ORDER BY id FOR UPDATE;
  IF p_source = p_target OR (SELECT count(*) FROM persons
       WHERE id IN (p_source, p_target) AND merged_into_id IS NULL) <> 2 THEN
    RAISE EXCEPTION 'both people must exist, differ and not be merged already' USING ERRCODE = 'check_violation';
  END IF;
  UPDATE persons SET merged_into_id = p_target WHERE id = p_source OR merged_into_id = p_source;
  -- "Not the source" now also means "not the target", unless a person confirmed the face.
  INSERT INTO face_rejections (face_id, person_id, decided_by, decided_at)
  SELECT r.face_id, p_target, r.decided_by, r.decided_at
  FROM face_rejections r JOIN faces f ON f.id = r.face_id
  WHERE r.person_id = p_source
    AND NOT (f.person_status = 'confirmed' AND f.person_id IN (p_source, p_target))
  ON CONFLICT DO NOTHING;
  DELETE FROM face_rejections WHERE person_id = p_source;
  -- Drop suggestions that this rules out, then move the rest.
  UPDATE faces f SET person_id = NULL, person_status = 'none', match_score = NULL
  WHERE f.person_status = 'suggested' AND f.person_id IN (p_source, p_target)
    AND EXISTS (SELECT 1 FROM face_rejections r WHERE r.face_id = f.id AND r.person_id = p_target);
  UPDATE faces SET person_id = p_target,
                   decided_at = CASE WHEN decided_by IS NULL THEN decided_at ELSE clock_timestamp() END
  WHERE person_id = p_source;
  UPDATE ai_facts SET person_id = p_target WHERE person_id = p_source;
  -- People in videos.
  UPDATE video_people t
  SET status = s.status, source = s.source, photo_count = s.photo_count,
      evidence_asset_ids = s.evidence_asset_ids, decided_by = s.decided_by,
      decided_at = CASE WHEN s.decided_by IS NULL THEN s.decided_at ELSE clock_timestamp() END
  FROM video_people s
  WHERE t.person_id = p_target AND s.person_id = p_source AND s.asset_id = t.asset_id
    AND array_position(ARRAY['probable', 'removed', 'confirmed'], s.status)
      > array_position(ARRAY['probable', 'removed', 'confirmed'], t.status);
  DELETE FROM video_people s USING video_people t
  WHERE s.person_id = p_source AND t.person_id = p_target AND t.asset_id = s.asset_id;
  UPDATE video_people SET person_id = p_target,
                          decided_at = CASE WHEN decided_by IS NULL THEN decided_at ELSE clock_timestamp() END
  WHERE person_id = p_source;
END $$;

-- ---------------------------------------------------------------- a new photo for an old path

-- As in 0007, plus the decisions about the people of a video.
CREATE OR REPLACE FUNCTION carry_forward_user_data(p_from bigint, p_to bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO asset_tags (asset_id, tag_id, source, status, model_id, confidence, decided_by, decided_at)
  SELECT p_to, tag_id, source, status, model_id, confidence, decided_by, decided_at
  FROM asset_tags WHERE asset_id = p_from AND decided_by IS NOT NULL
  ON CONFLICT (asset_id, tag_id) DO NOTHING;
  INSERT INTO asset_dates (asset_id, source, taken_at, precision, utc_offset_minutes, status, decided_by, decided_at)
  SELECT p_to, source, taken_at, precision, utc_offset_minutes, status, decided_by, decided_at
  FROM asset_dates WHERE asset_id = p_from AND status = 'confirmed';
  INSERT INTO asset_locations (asset_id, source, lat, lon, place_id, status, confidence, evidence, decided_by, decided_at, batch_id)
  SELECT p_to, source, lat, lon, place_id, status, confidence, evidence, decided_by, decided_at, batch_id
  FROM asset_locations WHERE asset_id = p_from AND status IN ('confirmed', 'rejected')
  ON CONFLICT DO NOTHING;
  INSERT INTO asset_descriptions (asset_id, source, language, body, status, decided_by, decided_at)
  SELECT p_to, source, language, body, status, decided_by, decided_at
  FROM asset_descriptions WHERE asset_id = p_from AND source = 'human'
  ON CONFLICT DO NOTHING;
  INSERT INTO user_asset_state (user_id, asset_id, rating, is_favourite)
  SELECT user_id, p_to, rating, is_favourite FROM user_asset_state WHERE asset_id = p_from
  ON CONFLICT DO NOTHING;
  INSERT INTO set_items (set_id, asset_id, position, added_by, added_at)
  SELECT set_id, p_to, position, added_by, added_at FROM set_items WHERE asset_id = p_from
  ON CONFLICT DO NOTHING;
  INSERT INTO video_people (asset_id, person_id, source, status, photo_count, evidence_asset_ids, decided_by, decided_at)
  SELECT p_to, person_id, source, status, photo_count, evidence_asset_ids, decided_by, decided_at
  FROM video_people WHERE asset_id = p_from AND decided_by IS NOT NULL AND mm_is_video(p_to)
  ON CONFLICT DO NOTHING;
END $$;

-- ---------------------------------------------------------------- a place from nearby photos

-- same_folder_photos: the place of the nearby photos, when they agree. Automatic like a GPS position
-- (auto, or rejected by a person), but the lowest claim of all and always approximate. At most one
-- per video, and only on videos.
ALTER TABLE asset_locations DROP CONSTRAINT asset_locations_source_check;
ALTER TABLE asset_locations ADD CONSTRAINT asset_locations_source_check
  CHECK (source IN ('exif_gps', 'video_gps', 'xmp', 'nearby_photos', 'folder_name', 'same_folder_photos', 'human'));
ALTER TABLE asset_locations DROP CONSTRAINT asset_locations_source_status_check;
ALTER TABLE asset_locations ADD CONSTRAINT asset_locations_source_status_check CHECK (
  CASE WHEN source IN ('exif_gps', 'video_gps', 'xmp', 'same_folder_photos') THEN status IN ('auto', 'rejected')
       WHEN source = 'human' THEN status IN ('confirmed', 'retracted')
       ELSE place_id IS NOT NULL AND status IN ('suggested', 'confirmed', 'rejected') END);
CREATE UNIQUE INDEX asset_locations_one_borrowed ON asset_locations (asset_id) WHERE source = 'same_folder_photos';
CREATE TRIGGER asset_locations_video_only BEFORE INSERT OR UPDATE OF asset_id, source ON asset_locations
  FOR EACH ROW WHEN (NEW.source = 'same_folder_photos') EXECUTE FUNCTION video_only('places from nearby photos');

-- As in 0008; same_folder_photos also carries the photos it came from ({"asset_ids": [...]}).
ALTER TABLE asset_locations DROP CONSTRAINT asset_locations_evidence_check;
ALTER TABLE asset_locations ADD CONSTRAINT asset_locations_evidence_check CHECK (
  CASE
    WHEN evidence IS NULL THEN true
    WHEN source NOT IN ('nearby_photos', 'folder_name', 'same_folder_photos') OR jsonb_typeof(evidence) <> 'object' THEN false
    ELSE
      CASE jsonb_typeof(evidence -> 'asset_ids')
        WHEN 'array' THEN jsonb_array_length(evidence -> 'asset_ids') <= 10
          AND NOT jsonb_path_exists(evidence, '$.asset_ids[*] ? (@.type() != "number" || @ < 1 || @ != @.floor())')
        ELSE evidence -> 'asset_ids' IS NULL
      END
      AND CASE jsonb_typeof(evidence -> 'folder_id')
        WHEN 'number' THEN NOT jsonb_path_exists(evidence, '$.folder_id ? (@ < 1 || @ != @.floor())')
        ELSE evidence -> 'folder_id' IS NULL
      END
  END);

-- As in 0017: latest confirmed entry, then exif_gps, video_gps, xmp, and same_folder_photos last.
-- A place from nearby photos is approximate even when it is a point (the middle of the photos).
CREATE OR REPLACE FUNCTION apply_asset_location() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_asset bigint := CASE WHEN TG_OP = 'DELETE' THEN OLD.asset_id ELSE NEW.asset_id END;
        l asset_locations; v_lat double precision; v_lon double precision; v_approx boolean;
BEGIN
  SELECT * INTO l FROM asset_locations WHERE asset_id = v_asset AND status IN ('confirmed', 'auto')
  ORDER BY (status = 'confirmed') DESC, decided_at DESC NULLS LAST,
           array_position(ARRAY['exif_gps', 'video_gps', 'xmp', 'same_folder_photos'], source), id DESC
  LIMIT 1;
  IF FOUND THEN
    v_lat := l.lat; v_lon := l.lon; v_approx := l.lat IS NULL OR l.source = 'same_folder_photos';
    IF l.lat IS NULL THEN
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

-- ---------------------------------------------------------------- the rule

-- The nearby photos of videos (all videos if p_videos is null): images with a present, visible file
-- in the folder of a present, visible file of the video (the same folder means the same source),
-- taken within 30 minutes of it, inclusive. Both need a time of day (minute or second precision): a
-- date from a folder name is midnight and says nothing about the hour. Visible: as "Sources" in
-- docs/architecture.md (not in [Originals], in a source in use); local files count like library files.
CREATE FUNCTION video_nearby_photos(p_videos bigint[] DEFAULT NULL)
RETURNS TABLE (video_id bigint, photo_id bigint, gap_seconds double precision) LANGUAGE sql STABLE AS $$
  SELECT v.id, p.id, abs(extract(epoch FROM p.taken_at - v.taken_at))::double precision
  FROM assets v
  JOIN asset_files vf ON vf.asset_id = v.id AND vf.status = 'present' AND NOT vf.in_originals
  JOIN asset_files pf ON pf.folder_id = vf.folder_id AND pf.status = 'present' AND NOT pf.in_originals
  JOIN assets p ON p.id = pf.asset_id
  WHERE v.asset_type = 'video' AND (p_videos IS NULL OR v.id = ANY (p_videos))
    AND v.taken_precision IN ('minute', 'second')
    AND p.asset_type = 'image' AND p.taken_precision IN ('minute', 'second')
    AND p.taken_at BETWEEN v.taken_at - interval '30 minutes' AND v.taken_at + interval '30 minutes'
    AND vf.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
    AND pf.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
  GROUP BY v.id, p.id
$$;

-- Brings the guesses and the borrowed place of videos (all if p_videos is null) up to date, and
-- returns what changed: (video, person, 'people') for each row of video_people added, changed or
-- dropped, and (video, null, 'location') for each borrowed place added, changed or dropped. Touches
-- only undecided rows: probable people and an automatic borrowed place.
--
-- People: every person confirmed on a face of a nearby photo (any face model), with the number of
-- those photos and up to 10 of them, closest in time first. A person removed from the video is never
-- added again; a confirmed one stays as decided.
-- Place: of the nearby photos with a location, if they all have the same place_id, that place alone
-- (lat and lon null, so it moves with the place); else, if every one lies within 0.5 km of their mean
-- point (so any two within 1 km), that mean point, rounded to 6 decimals, without a place; else
-- nothing (they disagree). The claim never wins over the video's own position or a
-- person's entry (apply_asset_location), and a rejected one is never changed.
--
-- One run at a time (advisory lock), so a single video and the whole library cannot interleave. Runs
-- in the transaction of the job that calls it (borrow_from_photos), at trigger depth 0, so the
-- *_protect triggers guard the decisions.
CREATE FUNCTION borrow_from_photos(p_videos bigint[] DEFAULT NULL)
RETURNS TABLE (asset_id bigint, person_id bigint, aspect text) LANGUAGE plpgsql AS $$
#variable_conflict use_column
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('borrow_from_photos', 0));

  RETURN QUERY
  WITH near AS MATERIALIZED (SELECT * FROM video_nearby_photos(p_videos)),
  seen AS (
    SELECT DISTINCT n.video_id, f.person_id, n.photo_id, n.gap_seconds
    FROM near n JOIN faces f ON f.asset_id = n.photo_id AND f.person_status = 'confirmed'),
  want AS (
    SELECT s.video_id, s.person_id, count(*)::integer AS photo_count,
           (array_agg(s.photo_id ORDER BY s.gap_seconds, s.photo_id))[1:10] AS evidence
    FROM seen s GROUP BY s.video_id, s.person_id),
  gone AS (
    DELETE FROM video_people vp
    WHERE vp.decided_by IS NULL AND (p_videos IS NULL OR vp.asset_id = ANY (p_videos))
      AND NOT EXISTS (SELECT 1 FROM want w WHERE w.video_id = vp.asset_id AND w.person_id = vp.person_id)
    RETURNING vp.asset_id, vp.person_id),
  put AS (
    INSERT INTO video_people AS vp (asset_id, person_id, source, status, photo_count, evidence_asset_ids)
    SELECT w.video_id, w.person_id, 'same_folder_photos', 'probable', w.photo_count, w.evidence FROM want w
    ON CONFLICT ON CONSTRAINT video_people_pkey DO UPDATE
      SET photo_count = EXCLUDED.photo_count, evidence_asset_ids = EXCLUDED.evidence_asset_ids
      WHERE vp.decided_by IS NULL
        AND (vp.photo_count, vp.evidence_asset_ids)
            IS DISTINCT FROM (EXCLUDED.photo_count, EXCLUDED.evidence_asset_ids)
    RETURNING vp.asset_id, vp.person_id)
  SELECT g.asset_id, g.person_id, 'people'::text FROM gone g
  UNION ALL
  SELECT p.asset_id, p.person_id, 'people'::text FROM put p;

  RETURN QUERY
  WITH near AS MATERIALIZED (SELECT * FROM video_nearby_photos(p_videos)),
  pts AS (
    SELECT n.video_id, n.photo_id, n.gap_seconds, a.lat, a.lon, a.place_id
    FROM near n JOIN assets a ON a.id = n.photo_id
    WHERE a.lat IS NOT NULL),
  mid AS (
    SELECT t.video_id, avg(t.lat) AS lat, avg(t.lon) AS lon,
           bool_and(t.place_id IS NOT NULL) AND count(DISTINCT t.place_id) = 1 AS one_place,
           min(t.place_id) AS place_id,
           (array_agg(t.photo_id ORDER BY t.gap_seconds, t.photo_id))[1:10] AS evidence
    FROM pts t GROUP BY t.video_id),
  far AS (
    SELECT t.video_id,
           max(sqrt(((t.lat - m.lat) * 110.574) ^ 2
                    + ((t.lon - m.lon) * 111.320 * cos(radians(m.lat))) ^ 2)) AS km
    FROM pts t JOIN mid m ON m.video_id = t.video_id
    GROUP BY t.video_id),
  want AS (
    SELECT m.video_id,
           CASE WHEN NOT m.one_place THEN round(m.lat::numeric, 6)::double precision END AS lat,
           CASE WHEN NOT m.one_place THEN round(m.lon::numeric, 6)::double precision END AS lon,
           CASE WHEN m.one_place THEN m.place_id END AS place_id,
           m.evidence
    FROM mid m JOIN far f ON f.video_id = m.video_id
    WHERE m.one_place
       OR (f.km <= 0.5 AND NOT (round(m.lat::numeric, 6) = 0 AND round(m.lon::numeric, 6) = 0))),
  gone AS (
    DELETE FROM asset_locations l
    WHERE l.source = 'same_folder_photos' AND l.status = 'auto'
      AND (p_videos IS NULL OR l.asset_id = ANY (p_videos))
      AND NOT EXISTS (SELECT 1 FROM want w WHERE w.video_id = l.asset_id)
    RETURNING l.asset_id),
  put AS (
    INSERT INTO asset_locations AS l (asset_id, source, lat, lon, place_id, status, evidence)
    SELECT w.video_id, 'same_folder_photos', w.lat, w.lon, w.place_id, 'auto',
           jsonb_build_object('asset_ids', to_jsonb(w.evidence))
    FROM want w
    ON CONFLICT (asset_id) WHERE source = 'same_folder_photos' DO UPDATE
      SET lat = EXCLUDED.lat, lon = EXCLUDED.lon, place_id = EXCLUDED.place_id, evidence = EXCLUDED.evidence
      WHERE l.status = 'auto'
        AND (l.lat, l.lon, l.place_id, l.evidence)
            IS DISTINCT FROM (EXCLUDED.lat, EXCLUDED.lon, EXCLUDED.place_id, EXCLUDED.evidence)
    RETURNING l.asset_id)
  SELECT g.asset_id, NULL::bigint, 'location'::text FROM gone g
  UNION ALL
  SELECT p.asset_id, NULL::bigint, 'location'::text FROM put p;
END $$;

-- ---------------------------------------------------------------- the job and when it is queued

-- dedupe_key 'asset:<video id>' with asset_id = that video, or 'library' (every video, no asset_id):
-- the NAS runner queues 'library' at start and every 24 hours, which is also the backfill. Short,
-- pure SQL; after the import jobs, before sidecars.
INSERT INTO job_types VALUES ('borrow_from_photos', 'nas', 35, 3, 300);
ALTER TABLE jobs ADD CONSTRAINT jobs_borrow_key_check CHECK (
  job_type <> 'borrow_from_photos'
  OR (asset_id IS NULL AND dedupe_key = 'library')
  OR (asset_id IS NOT NULL AND dedupe_key = 'asset:' || asset_id));
CREATE TRIGGER jobs_borrow_video_only BEFORE INSERT ON jobs
  FOR EACH ROW WHEN (NEW.job_type = 'borrow_from_photos' AND NEW.asset_id IS NOT NULL)
  EXECUTE FUNCTION video_only('nearby-photo jobs');

-- The videos that a photo is a nearby photo of, if it was taken at p_at (null: none).
CREATE FUNCTION videos_near_photo(p_photo bigint, p_at timestamp) RETURNS SETOF bigint LANGUAGE sql STABLE AS $$
  SELECT DISTINCT v.id
  FROM asset_files pf
  JOIN asset_files vf ON vf.folder_id = pf.folder_id AND vf.status = 'present' AND NOT vf.in_originals
  JOIN assets v ON v.id = vf.asset_id
  WHERE p_at IS NOT NULL AND pf.asset_id = p_photo AND pf.status = 'present' AND NOT pf.in_originals
    AND v.asset_type = 'video' AND v.taken_precision IN ('minute', 'second')
    AND v.taken_at BETWEEN p_at - interval '30 minutes' AND p_at + interval '30 minutes'
    AND pf.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
    AND vf.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
$$;

-- A video's date changed: queue it if it has a guess or a borrowed place that may have to go, or a
-- nearby photo with a location or a confirmed face now. A photo's date or place changed: queue the
-- videos it was near and is near now, but only if it has a location or a confirmed face at all (most
-- photos have neither, so imports and re-dating pay one index lookup per photo).
CREATE FUNCTION assets_queue_borrow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v bigint;
BEGIN
  IF NEW.asset_type = 'video' THEN
    IF EXISTS (SELECT 1 FROM video_people WHERE asset_id = NEW.id AND decided_by IS NULL)
       OR EXISTS (SELECT 1 FROM asset_locations
                  WHERE asset_id = NEW.id AND source = 'same_folder_photos' AND status = 'auto')
       OR EXISTS (SELECT 1 FROM video_nearby_photos(ARRAY[NEW.id]) n JOIN assets p ON p.id = n.photo_id
                  WHERE p.lat IS NOT NULL
                     OR EXISTS (SELECT 1 FROM faces f WHERE f.asset_id = p.id AND f.person_status = 'confirmed')) THEN
      PERFORM enqueue_job('borrow_from_photos', 'asset:' || NEW.id, NEW.id);
    END IF;
    RETURN NULL;
  END IF;
  IF OLD.lat IS NULL AND NEW.lat IS NULL
     AND NOT EXISTS (SELECT 1 FROM faces WHERE asset_id = NEW.id AND person_status = 'confirmed') THEN
    RETURN NULL;
  END IF;
  FOR v IN
    SELECT videos_near_photo(NEW.id, CASE WHEN OLD.taken_precision IN ('minute', 'second') THEN OLD.taken_at END)
    UNION
    SELECT videos_near_photo(NEW.id, CASE WHEN NEW.taken_precision IN ('minute', 'second') THEN NEW.taken_at END)
  LOOP
    PERFORM enqueue_job('borrow_from_photos', 'asset:' || v, v);
  END LOOP;
  RETURN NULL;
END $$;
CREATE TRIGGER assets_queue_borrow AFTER UPDATE OF taken_at, taken_precision, lat, lon, place_id ON assets
  FOR EACH ROW WHEN ((OLD.taken_at, OLD.taken_precision) IS DISTINCT FROM (NEW.taken_at, NEW.taken_precision)
                     OR (NEW.asset_type = 'image'
                         AND (OLD.lat, OLD.lon, OLD.place_id) IS DISTINCT FROM (NEW.lat, NEW.lon, NEW.place_id)))
  EXECUTE FUNCTION assets_queue_borrow();

-- A face was confirmed as somebody, or stopped being confirmed as somebody: queue the videos its photo
-- is near. A merge is left out: merge_persons moves the videos' people itself.
CREATE FUNCTION faces_queue_borrow() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v bigint; t timestamp;
BEGIN
  IF OLD.person_status = 'confirmed' AND NEW.person_status = 'confirmed'
     AND EXISTS (SELECT 1 FROM persons WHERE id = OLD.person_id AND merged_into_id = NEW.person_id) THEN
    RETURN NULL;
  END IF;
  SELECT taken_at INTO t FROM assets WHERE id = NEW.asset_id AND taken_precision IN ('minute', 'second');
  FOR v IN SELECT videos_near_photo(NEW.asset_id, t) LOOP
    PERFORM enqueue_job('borrow_from_photos', 'asset:' || v, v);
  END LOOP;
  RETURN NULL;
END $$;
CREATE TRIGGER faces_queue_borrow AFTER UPDATE OF person_id, person_status ON faces
  FOR EACH ROW WHEN ((OLD.person_status = 'confirmed' OR NEW.person_status = 'confirmed')
                     AND (OLD.person_id, OLD.person_status) IS DISTINCT FROM (NEW.person_id, NEW.person_status))
  EXECUTE FUNCTION faces_queue_borrow();
