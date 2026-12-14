-- Phase 4, the AI worker (docs/architecture.md, "AI worker"): which model a result comes from, a
-- vector index for faces without a decision, and face revisions that ignore regrouping.

-- The model the worker names for a kind ('face' or 'embedding'). Returns its ai_models ID when it is
-- the active model of that kind. If no model of that kind is active, or the active one has no stored
-- result yet (a mistaken first start), this model is created if needed and becomes the active one.
-- Returns NULL when another model is active and already has results: the worker must not run.
CREATE FUNCTION use_ai_model(p_kind text, p_provider text, p_name text, p_version text) RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE v_active ai_models; v_id bigint;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('ai_models:' || p_kind, 0));
  SELECT * INTO v_active FROM ai_models WHERE kind = p_kind AND is_active;
  IF FOUND AND (v_active.provider, v_active.name, v_active.version) = (p_provider, p_name, p_version) THEN
    RETURN v_active.id;
  END IF;
  IF FOUND AND (
       EXISTS (SELECT 1 FROM faces WHERE model_id = v_active.id)
    OR EXISTS (SELECT 1 FROM face_clusters WHERE model_id = v_active.id)
    OR EXISTS (SELECT 1 FROM asset_embeddings WHERE model_id = v_active.id)
    OR EXISTS (SELECT 1 FROM query_embeddings WHERE model_id = v_active.id)
    OR EXISTS (SELECT 1 FROM asset_descriptions WHERE model_id = v_active.id)
    OR EXISTS (SELECT 1 FROM ai_questions WHERE answer_model_id = v_active.id)
    OR EXISTS (SELECT 1 FROM asset_tags WHERE model_id = v_active.id)) THEN
    RETURN NULL;
  END IF;
  UPDATE ai_models SET is_active = false WHERE kind = p_kind AND is_active;
  INSERT INTO ai_models (kind, provider, name, version, is_active)
  VALUES (p_kind, p_provider, p_name, p_version, true)
  ON CONFLICT (kind, provider, name, version) DO UPDATE SET is_active = true
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- suggest_people for a person searches faces nobody has decided yet. Queries must use this exact
-- expression and predicate, like faces_confirmed_hnsw.
CREATE INDEX faces_undecided_hnsw ON faces
  USING hnsw ((embedding::halfvec(512)) halfvec_cosine_ops) WHERE decided_by IS NULL;

-- Regrouping (cluster_faces) rewrites cluster_id on many faces. That must not change their revision,
-- or a person reviewing faces would get revision conflicts every time the faces are regrouped.
DROP TRIGGER faces_revision ON faces;
CREATE TRIGGER faces_revision
  BEFORE UPDATE OF asset_id, model_id, x, y, w, h, detection_score, embedding,
                   person_id, person_status, match_score, decided_by, decided_at ON faces
  FOR EACH ROW EXECUTE FUNCTION bump_revision();
