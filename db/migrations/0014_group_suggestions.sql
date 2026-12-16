-- Names suggested sooner, and a suggested name for each group of unnamed faces
-- (docs/architecture.md, "AI worker", "Suggested name of a group").

-- suggest_people waited behind make_previews (50) and derive_tags (40) and never ran during a long
-- import. These jobs are short, and a photo gets one only after its previews exist, so they cannot
-- hold previews up for long.
UPDATE job_types SET priority = 55 WHERE job_type = 'suggest_people';
UPDATE jobs SET priority = 55
WHERE job_type = 'suggest_people' AND status IN ('queued', 'running') AND priority < 55;

-- One job for all groups (dedupe_key 'library'). It goes before the suggest_people backlog, because
-- somebody is looking at the groups.
INSERT INTO job_types VALUES ('suggest_groups', 'nas', 56, 3, 120);

-- The confirmed face that looks most like the group. The suggested person is whoever that face is
-- confirmed as now, so merging and renaming need no change here, and a face that is no longer
-- confirmed suggests nobody.
ALTER TABLE face_clusters
  ADD COLUMN match_face_id bigint REFERENCES faces ON DELETE SET NULL,
  ADD COLUMN match_score real,
  ADD CHECK (match_face_id IS NULL OR match_score IS NOT NULL);
CREATE INDEX face_clusters_match ON face_clusters (match_face_id) WHERE match_face_id IS NOT NULL;

-- Sets the match of every group of the active face model, or of one group, and returns how many
-- changed. A group is compared by the mean of its undecided faces with the nearest confirmed face.
-- A person is left out if a quarter or more of those faces cannot be theirs: somebody said so
-- (face_rejections), or the person is already confirmed on another face of the same photo.
-- All groups: waits for a regrouping (the same lock as cluster_faces). One group: the caller holds
-- its row lock, and takes no other lock, so the two cannot deadlock.
CREATE FUNCTION suggest_face_clusters(p_min real, p_cluster_id bigint DEFAULT NULL) RETURNS integer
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

-- Queues suggest_groups for all groups. A run takes seconds, so decisions made one after another
-- share one: it starts 20 seconds after the first of them. While a run is going on, the next one
-- waits as long too.
CREATE FUNCTION queue_group_suggestions(p_created_by bigint DEFAULT NULL) RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE v_id bigint;
BEGIN
  v_id := enqueue_job('suggest_groups', 'library', NULL, '{}', NULL, p_created_by);
  UPDATE jobs SET run_after = now() + interval '20 seconds' WHERE id = v_id AND run_after <= now();
  RETURN v_id;
END $$;

-- The groups that exist now get their first suggestions soon after the server starts.
SELECT queue_group_suggestions() WHERE EXISTS (SELECT 1 FROM face_clusters);
