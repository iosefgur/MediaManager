\ir helpers.sql
BEGIN;
DO $$
DECLARE u bigint; a bigint; p bigint; m1 bigint; m2 bigint; e1 bigint; f bigint; g bigint; c bigint; rev integer; n bigint;
BEGIN
  u := pg_temp.new_user('member1');
  a := pg_temp.new_asset('a');

  -- The first model a worker names becomes the active one; naming it again returns the same row.
  m1 := use_ai_model('face', 'local', 'synthetic-face', 'v1');
  PERFORM pg_temp.ok(m1 IS NOT NULL AND (SELECT is_active FROM ai_models WHERE id = m1), 'first face model is active');
  PERFORM pg_temp.ok(use_ai_model('face', 'local', 'synthetic-face', 'v1') = m1, 'same model, same row');
  -- A mistaken first model without results is replaced.
  m2 := use_ai_model('face', 'local', 'synthetic-face', 'v2');
  PERFORM pg_temp.ok(m2 <> m1 AND (SELECT is_active FROM ai_models WHERE id = m2)
    AND NOT (SELECT is_active FROM ai_models WHERE id = m1), 'an unused active model is replaced');
  -- Kinds are separate.
  e1 := use_ai_model('embedding', 'local', 'synthetic-embedding', 'v1');
  PERFORM pg_temp.ok(e1 IS NOT NULL AND e1 NOT IN (m1, m2), 'embedding model is separate');

  -- Once the active model has results, another one is refused.
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding)
  VALUES (a, m2, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1)) RETURNING id INTO f;
  PERFORM pg_temp.ok(use_ai_model('face', 'local', 'synthetic-face', 'v1') IS NULL, 'a used active model stays');
  PERFORM pg_temp.ok((SELECT is_active FROM ai_models WHERE id = m2), 'and stays active');
  PERFORM pg_temp.ok(use_ai_model('face', 'local', 'synthetic-face', 'v2') = m2, 'the active one is still accepted');
  INSERT INTO asset_embeddings (asset_id, model_id, embedding) VALUES (a, e1, pg_temp.axis(768, 1));
  PERFORM pg_temp.ok(use_ai_model('embedding', 'local', 'synthetic-embedding', 'v2') IS NULL, 'embeddings count as results');

  -- Regrouping does not change a face's revision; a decision does.
  SELECT revision INTO rev FROM faces WHERE id = f;
  INSERT INTO face_clusters (model_id) VALUES (m2) RETURNING id INTO c;
  UPDATE faces SET cluster_id = c WHERE id = f;
  DELETE FROM face_clusters WHERE id = c;
  PERFORM pg_temp.ok((SELECT revision = rev AND cluster_id IS NULL FROM faces WHERE id = f), 'regrouping keeps the revision');
  INSERT INTO persons (name, created_by) VALUES ('Person A', u) RETURNING id INTO p;
  UPDATE faces SET person_id = p, person_status = 'suggested', match_score = 0.7 WHERE id = f;
  PERFORM pg_temp.ok((SELECT revision = rev + 1 FROM faces WHERE id = f), 'a suggestion changes the revision');
  UPDATE faces SET embedding = pg_temp.axis(512, 2) WHERE id = f;
  PERFORM pg_temp.ok((SELECT revision = rev + 2 FROM faces WHERE id = f), 'reprocessing changes the revision');

  -- Faces without a decision are found through their own index expression and predicate.
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding)
  VALUES (a, m2, 0.5, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 3)) RETURNING id INTO g;
  UPDATE faces SET person_id = p, person_status = 'confirmed', decided_by = u, decided_at = clock_timestamp() WHERE id = g;
  SELECT id INTO n FROM faces WHERE decided_by IS NULL AND model_id = m2
    ORDER BY embedding::halfvec(512) <=> pg_temp.axis(512, 3)::halfvec(512) LIMIT 1;
  PERFORM pg_temp.ok(n = f, 'nearest undecided face skips decided ones');
  PERFORM pg_temp.ok(EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'faces_undecided_hnsw'
    AND indexdef LIKE '%hnsw%WHERE (decided_by IS NULL)%'), 'undecided face index exists');
END $$;
ROLLBACK;
