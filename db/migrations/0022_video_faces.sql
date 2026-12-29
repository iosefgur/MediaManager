-- Faces in videos (docs/architecture.md "Faces in videos"; approved by the user on 2026-12-28). This
-- replaces "videos get no faces" of 0017 for faces only: videos still get no search embedding, no AI
-- description or tags and no questions to the AI.
--
-- The NAS runner takes frames from a video's local playback copy (sample_video_frames: one every
-- 10 s, scene changes, at least 3, near-identical ones dropped) and the AI worker finds the faces in
-- them with the photo face model (detect_video_faces). The worker merges the faces of one person
-- across the frames of the video into a track and keeps the 2 or 3 clearest of each, each with its
-- time in the video. The server keeps a small crop of each kept face on its own disk; frames are
-- deleted once the faces are stored. Nothing is read from or written to a source.
--
-- Video faces never go into face groups. They get name suggestions like photo faces (a stricter
-- cut-off, a setting) and can be named, refused, marked unknown or not a face. A confirmed face on a
-- video makes the person confirmed in that video (video_people), replacing a guess from nearby
-- photos; photo counts never include videos.

-- ---------------------------------------------------------------- faces on videos

-- video_ms: the time in the video of the frame the face was found in (from the start, in ms).
-- video_track: the worker's number for one person within the video in one run (the faces of a track
-- are the same person as far as the worker can tell); the server keeps the numbers of a re-run apart
-- from those of older faces it keeps. Both are set exactly on faces of videos (faces_media_kind), and
-- the box is in fractions of that frame. A face on a video is never in a group.
ALTER TABLE faces
  ADD COLUMN video_ms integer CHECK (video_ms >= 0),
  ADD COLUMN video_track smallint CHECK (video_track >= 0);
ALTER TABLE faces ADD CONSTRAINT faces_video_check CHECK ((video_ms IS NULL) = (video_track IS NULL));
ALTER TABLE faces ADD CONSTRAINT faces_video_ungrouped_check CHECK (video_ms IS NULL OR cluster_id IS NULL);

-- Replaces faces_image_only (0017): a face on a video has its time in the video, a face on an image
-- has none. Same SQLSTATE as before (check_violation), so a face without a time still cannot be put
-- on a video.
DROP TRIGGER faces_image_only ON faces;
CREATE FUNCTION faces_media_kind() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF mm_is_video(NEW.asset_id) THEN
    IF NEW.video_ms IS NULL THEN
      RAISE EXCEPTION 'a face on video % needs its time in the video', NEW.asset_id USING ERRCODE = 'check_violation';
    END IF;
  ELSIF NEW.video_ms IS NOT NULL THEN
    RAISE EXCEPTION 'only faces on videos have a time in the video (asset %)', NEW.asset_id USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER faces_media_kind BEFORE INSERT OR UPDATE OF asset_id, video_ms ON faces
  FOR EACH ROW EXECUTE FUNCTION faces_media_kind();

-- As in 0013, plus the two new columns: a re-run that moves a face to another frame changes it.
DROP TRIGGER faces_revision ON faces;
CREATE TRIGGER faces_revision
  BEFORE UPDATE OF asset_id, model_id, x, y, w, h, detection_score, embedding, video_ms, video_track,
                   person_id, person_status, match_score, decided_by, decided_at ON faces
  FOR EACH ROW EXECUTE FUNCTION bump_revision();

-- When the faces of a video were last looked for (like previews_at), also when none were found, so
-- requeue and the full run know which videos are done. Videos only.
ALTER TABLE assets ADD COLUMN video_faces_at timestamptz;
ALTER TABLE assets ADD CONSTRAINT assets_video_faces_check CHECK (asset_type = 'video' OR video_faces_at IS NULL);

-- ---------------------------------------------------------------- people of a video from its faces

-- video_face: the person is confirmed in the video because a member confirmed one of their faces in
-- it. Such a row is always confirmed (video_people_human_check), and goes when the person's last
-- confirmed face in the video stops being confirmed; the rule may then make its guess again.
ALTER TABLE video_people DROP CONSTRAINT video_people_source_check;
ALTER TABLE video_people ADD CONSTRAINT video_people_source_check
  CHECK (source IN ('same_folder_photos', 'human', 'video_face'));

-- A face on a video confirmed as somebody: that person is confirmed in the video. A guess or a removal
-- becomes a confirmation from the face (the newer human decision wins, as a confirmed face overrides
-- its own rejections). A row confirmed already keeps its source and decider, but takes the face's
-- decided_at, so an undo of an older bulkSetVideoPeople change no longer matches it and cannot turn
-- it back into a guess. The face stopped being confirmed (cleared, marked unknown or not a face,
-- confirmed as somebody else) and was the person's last confirmed face in the video: a row that came
-- from faces goes, and the video is queued for the rule, which may make its guess again. A merge is
-- left out: merge_persons moves the rows itself. Runs inside a trigger, so the *_protect triggers do
-- not stop it, and it is not journalled (face decisions are not undone with undoChange).
CREATE FUNCTION faces_video_people() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF OLD.person_status = 'confirmed' AND NEW.person_status = 'confirmed'
       AND EXISTS (SELECT 1 FROM persons WHERE id = OLD.person_id AND merged_into_id = NEW.person_id) THEN
      RETURN NULL;
    END IF;
    IF OLD.person_status = 'confirmed'
       AND (NEW.person_status <> 'confirmed' OR NEW.person_id IS DISTINCT FROM OLD.person_id)
       AND NOT EXISTS (SELECT 1 FROM faces f WHERE f.asset_id = OLD.asset_id AND f.person_id = OLD.person_id
                       AND f.person_status = 'confirmed') THEN
      DELETE FROM video_people WHERE asset_id = OLD.asset_id AND person_id = OLD.person_id AND source = 'video_face';
      IF FOUND THEN
        PERFORM enqueue_job('borrow_from_photos', 'asset:' || OLD.asset_id, OLD.asset_id);
      END IF;
    END IF;
  END IF;
  IF NEW.person_status = 'confirmed'
     AND (TG_OP = 'INSERT' OR OLD.person_status <> 'confirmed' OR OLD.person_id IS DISTINCT FROM NEW.person_id) THEN
    INSERT INTO video_people AS vp (asset_id, person_id, source, status, decided_by, decided_at)
    VALUES (NEW.asset_id, NEW.person_id, 'video_face', 'confirmed', NEW.decided_by, NEW.decided_at)
    ON CONFLICT ON CONSTRAINT video_people_pkey DO UPDATE
      SET status = 'confirmed',
          source = CASE WHEN vp.status = 'confirmed' THEN vp.source ELSE 'video_face' END,
          decided_by = CASE WHEN vp.status = 'confirmed' THEN vp.decided_by ELSE EXCLUDED.decided_by END,
          decided_at = EXCLUDED.decided_at;
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER faces_video_people AFTER UPDATE OF person_id, person_status ON faces
  FOR EACH ROW WHEN (NEW.video_ms IS NOT NULL
                     AND (OLD.person_status = 'confirmed' OR NEW.person_status = 'confirmed')
                     AND (OLD.person_id, OLD.person_status) IS DISTINCT FROM (NEW.person_id, NEW.person_status))
  EXECUTE FUNCTION faces_video_people();
CREATE TRIGGER faces_video_people_insert AFTER INSERT ON faces
  FOR EACH ROW WHEN (NEW.video_ms IS NOT NULL AND NEW.person_status = 'confirmed')
  EXECUTE FUNCTION faces_video_people();

-- While a person has a confirmed face in a video, they stay confirmed in it: their row can be neither
-- removed, turned back into a guess, deleted nor given to somebody else. bulkSetVideoPeople leaves such
-- pairs out (skipped); this only catches mistakes. Not while the video itself is being deleted.
CREATE FUNCTION video_people_keep_faces() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (TG_OP = 'DELETE' OR NEW.status <> 'confirmed' OR NEW.person_id <> OLD.person_id OR NEW.asset_id <> OLD.asset_id)
     AND EXISTS (SELECT 1 FROM faces f WHERE f.asset_id = OLD.asset_id AND f.person_id = OLD.person_id
                 AND f.person_status = 'confirmed')
     AND EXISTS (SELECT 1 FROM assets WHERE id = OLD.asset_id) THEN
    RAISE EXCEPTION 'person % has a confirmed face in video %', OLD.person_id, OLD.asset_id
      USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
END $$;
CREATE TRIGGER video_people_keep_faces BEFORE UPDATE OR DELETE ON video_people
  FOR EACH ROW WHEN (OLD.status = 'confirmed') EXECUTE FUNCTION video_people_keep_faces();

-- A person removed from a video ("not in this video") is never suggested for its faces: a removal
-- takes back their suggestions on the video's faces. When the removal is undone or overruled, the
-- video's undecided faces are suggested for again.
CREATE FUNCTION video_people_face_suggestions() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.status = 'removed' THEN
    UPDATE faces SET person_id = NULL, person_status = 'none', match_score = NULL
    WHERE asset_id = NEW.asset_id AND person_id = NEW.person_id AND person_status = 'suggested';
  ELSIF TG_OP = 'UPDATE' AND OLD.status = 'removed'
        AND EXISTS (SELECT 1 FROM faces WHERE asset_id = NEW.asset_id AND decided_by IS NULL) THEN
    PERFORM enqueue_job('suggest_people', 'asset:' || NEW.asset_id, NEW.asset_id);
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER video_people_face_suggestions AFTER INSERT OR UPDATE OF status, person_id ON video_people
  FOR EACH ROW EXECUTE FUNCTION video_people_face_suggestions();

-- As in 0006, plus: a face on a video is never suggested as a person removed from that video.
CREATE OR REPLACE FUNCTION faces_check_person() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM persons WHERE id = NEW.person_id AND merged_into_id IS NOT NULL) THEN
    RAISE EXCEPTION 'person % was merged into another person', NEW.person_id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.person_status = 'suggested' AND EXISTS (
       SELECT 1 FROM face_rejections WHERE face_id = NEW.id AND person_id = NEW.person_id) THEN
    RAISE EXCEPTION 'person % was already rejected for face %', NEW.person_id, NEW.id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.person_status = 'suggested' AND NEW.video_ms IS NOT NULL AND EXISTS (
       SELECT 1 FROM video_people WHERE asset_id = NEW.asset_id AND person_id = NEW.person_id AND status = 'removed') THEN
    RAISE EXCEPTION 'person % was removed from video %', NEW.person_id, NEW.asset_id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.person_status = 'confirmed' THEN       -- a later confirmation overrides a rejection
    DELETE FROM face_rejections WHERE face_id = NEW.id AND person_id = NEW.person_id;
  END IF;
  RETURN NEW;
END $$;

-- As in 0020: a video face is in the video itself, not near it, so its confirmation queues no
-- videos nearby (faces_video_people queues the video when a guess may come back).
DROP TRIGGER faces_queue_borrow ON faces;
CREATE TRIGGER faces_queue_borrow AFTER UPDATE OF person_id, person_status ON faces
  FOR EACH ROW WHEN (NEW.video_ms IS NULL
                     AND (OLD.person_status = 'confirmed' OR NEW.person_status = 'confirmed')
                     AND (OLD.person_id, OLD.person_status) IS DISTINCT FROM (NEW.person_id, NEW.person_status))
  EXECUTE FUNCTION faces_queue_borrow();

-- ---------------------------------------------------------------- merging people

-- As in 0020, plus one step before the faces move: a suggestion of either person on a video from
-- which the merged person will be removed (one of them removed, neither confirmed) is dropped, because
-- faces_check_person would refuse it after the move.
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
  UPDATE faces f SET person_id = NULL, person_status = 'none', match_score = NULL
  WHERE f.person_status = 'suggested' AND f.person_id IN (p_source, p_target) AND f.video_ms IS NOT NULL
    AND EXISTS (SELECT 1 FROM video_people v WHERE v.asset_id = f.asset_id
                AND v.person_id IN (p_source, p_target) AND v.status = 'removed')
    AND NOT EXISTS (SELECT 1 FROM video_people v WHERE v.asset_id = f.asset_id
                    AND v.person_id IN (p_source, p_target) AND v.status = 'confirmed');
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

-- ---------------------------------------------------------------- group suggestions

-- As in 0014, with one change: a group is compared only with confirmed faces on photos, so naming
-- faces in videos changes nothing for the groups (photos keep their behaviour). Groups never hold a
-- video face (faces_video_ungrouped_check).
CREATE OR REPLACE FUNCTION suggest_face_clusters(p_min real, p_cluster_id bigint DEFAULT NULL) RETURNS integer
LANGUAGE plpgsql SET hnsw.iterative_scan = 'relaxed_order' SET hnsw.ef_search = '100' AS $$
DECLARE
  v_model bigint; v_changed integer; g record; v_face bigint; v_score real;
  ids bigint[] := '{}'; old_faces bigint[] := '{}'; new_faces bigint[] := '{}'; new_scores real[] := '{}';
BEGIN
  IF p_cluster_id IS NULL THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('face_clusters', 0));
  END IF;
  SELECT id INTO v_model FROM ai_models WHERE kind = 'face' AND is_active;
  FOR g IN
    WITH members AS (
      SELECT f.id, f.cluster_id, f.asset_id, f.embedding
      FROM faces f JOIN face_clusters c ON c.id = f.cluster_id
      WHERE f.decided_by IS NULL AND f.model_id = v_model AND c.model_id = v_model
        AND (p_cluster_id IS NULL OR c.id = p_cluster_id)),
    groups AS (
      SELECT cluster_id, count(*) AS n, avg(embedding)::halfvec(512) AS mean
      FROM members GROUP BY cluster_id HAVING count(*) >= 2),
    refused AS (
      SELECT m.id, m.cluster_id, r.person_id
      FROM members m JOIN face_rejections r ON r.face_id = m.id
      UNION
      SELECT m.id, m.cluster_id, o.person_id
      FROM members m JOIN faces o ON o.asset_id = m.asset_id AND o.person_status = 'confirmed'),
    barred AS (
      SELECT s.cluster_id, array_agg(s.person_id) AS persons
      FROM (SELECT cluster_id, person_id, count(*) AS n FROM refused GROUP BY cluster_id, person_id) s
      JOIN groups USING (cluster_id)
      WHERE s.n * 4 >= groups.n GROUP BY s.cluster_id)
    SELECT c.id, c.match_face_id, c.match_score, groups.mean,
           coalesce(barred.persons, '{}') AS barred
    FROM face_clusters c
      LEFT JOIN groups ON groups.cluster_id = c.id
      LEFT JOIN barred ON barred.cluster_id = c.id
    WHERE p_cluster_id IS NULL OR c.id = p_cluster_id
  LOOP
    v_face := NULL; v_score := NULL;
    IF g.mean IS NOT NULL THEN
      SELECT f.id, (1 - (f.embedding::halfvec(512) <=> g.mean))::real INTO v_face, v_score
      FROM faces f
      WHERE f.person_status = 'confirmed' AND f.model_id = v_model AND f.person_id <> ALL (g.barred)
        AND f.video_ms IS NULL
      ORDER BY f.embedding::halfvec(512) <=> g.mean LIMIT 1;
      IF v_score < p_min THEN v_face := NULL; v_score := NULL; END IF;
    END IF;
    IF (g.match_face_id, g.match_score) IS DISTINCT FROM (v_face, v_score) THEN
      ids := ids || g.id;
      old_faces := array_append(old_faces, g.match_face_id);
      new_faces := array_append(new_faces, v_face);
      new_scores := array_append(new_scores, v_score);
    END IF;
  END LOOP;
  -- Written at the end, so no group stays locked while the others are compared. A group that a
  -- decision changed in the meantime keeps the newer result.
  UPDATE face_clusters c SET match_face_id = n.new_face, match_score = n.score
  FROM unnest(ids, old_faces, new_faces, new_scores) AS n(id, old_face, new_face, score)
  WHERE c.id = n.id AND c.match_face_id IS NOT DISTINCT FROM n.old_face;
  GET DIAGNOSTICS v_changed = ROW_COUNT;
  RETURN v_changed;
END $$;

-- ---------------------------------------------------------------- the jobs

-- sample_video_frames (NAS runner, in the lane of make_playback, after it): frames from the playback
-- copy into <data_dir>/video-frames/<asset id>/, then detect_video_faces. detect_video_faces (AI
-- worker, after all photo work: the worker claims it only when a round of photo jobs leased nothing).
-- Both take dedupe_key 'asset:<video id>'; detect_video_faces carries the frames in its payload.
INSERT INTO job_types VALUES
  ('sample_video_frames', 'nas',    4,  3, 300),
  ('detect_video_faces',  'worker', 10, 5, 300);
ALTER TABLE jobs ADD CONSTRAINT jobs_video_faces_key_check CHECK (
  job_type NOT IN ('sample_video_frames', 'detect_video_faces')
  OR (asset_id IS NOT NULL AND dedupe_key = 'asset:' || asset_id));
-- {"frames": [{"ms": n, "width": n, "height": n}, ...]}: 1 to 400 frames, by time. Their files are
-- <data_dir>/video-frames/<asset id>/<ms>.jpg. A payload without frames would make the test NULL,
-- which a CHECK lets through, hence the coalesce; the CASE keeps jsonb_array_length off non-arrays.
ALTER TABLE jobs ADD CONSTRAINT jobs_video_frames_check CHECK (
  job_type <> 'detect_video_faces'
  OR coalesce(CASE WHEN jsonb_typeof(payload -> 'frames') = 'array' THEN
       jsonb_array_length(payload -> 'frames') BETWEEN 1 AND 400
       AND NOT jsonb_path_exists(payload,
             '$.frames[*] ? (!(@.ms.type() == "number" && @.ms >= 0 && @.ms == @.ms.floor()
                               && @.width.type() == "number" && @.width >= 1
                               && @.height.type() == "number" && @.height >= 1))')
     END, false));

-- As in 0018, for the new job types too.
DROP TRIGGER jobs_video_only ON jobs;
CREATE TRIGGER jobs_video_only BEFORE INSERT ON jobs
  FOR EACH ROW WHEN (NEW.job_type IN ('make_playback', 'sample_video_frames', 'detect_video_faces'))
  EXECUTE FUNCTION video_only('video jobs');

-- As in 0017, without suggest_people: the faces of a video get suggestions too (asset:<video id>).
DROP TRIGGER jobs_image_only ON jobs;
CREATE TRIGGER jobs_image_only BEFORE INSERT ON jobs
  FOR EACH ROW WHEN (NEW.asset_id IS NOT NULL AND NEW.job_type IN
    ('detect_faces', 'embed_image', 'describe_image', 'answer_question'))
  EXECUTE FUNCTION image_only('AI jobs');
