-- DEMO DATABASE ONLY (never the real one). Makes the search cut-off visible in a browser.
-- Run once against the demo database, for example:
--   psql -h 127.0.0.1 -p <port> -U postgres -d <demo database> -f backend/api/tests/demo_search_seed.sql
-- Needs an active embedding model (the demo data has one). It overwrites the embeddings of the first
-- 40 photos by ID and adds the query "zzdemo" (its embedding is stored, so no worker is needed):
--   photos  1-10: similarity 0.70 (strong)      photos 21-30: 0.09 (weak, only with include_weak)
--   photos 11-20: 0.12 (strong, near the edge)  photos 31-40: 0.03 (never listed by meaning)
-- Then search "zzdemo": 20 photos, weak_count 10; with include_weak 30 photos. Add a person's name:
-- "<name> zzdemo" lists only that person's photos among them.
WITH model AS (SELECT id FROM ai_models WHERE kind = 'embedding' AND is_active LIMIT 1),
     picked AS (SELECT id, row_number() OVER (ORDER BY id) AS rn FROM assets ORDER BY id LIMIT 40),
     level AS (SELECT id, CASE (rn - 1) / 10 WHEN 0 THEN 0.70 WHEN 1 THEN 0.12 WHEN 2 THEN 0.09 ELSE 0.03 END::real AS s
               FROM picked)
INSERT INTO asset_embeddings (asset_id, model_id, embedding)
SELECT l.id, (SELECT id FROM model),
       (ARRAY[l.s, sqrt(1 - l.s * l.s)::real] || array_fill(0::real, ARRAY[766]))::vector
FROM level l
ON CONFLICT (asset_id, model_id) DO UPDATE SET embedding = EXCLUDED.embedding;

INSERT INTO query_embeddings (model_id, query_key, embedding)
SELECT id, 'zzdemo', (ARRAY[1::real] || array_fill(0::real, ARRAY[767]))::vector
FROM ai_models WHERE kind = 'embedding' AND is_active
ON CONFLICT (model_id, query_key) DO UPDATE SET embedding = EXCLUDED.embedding, last_used_at = now();
