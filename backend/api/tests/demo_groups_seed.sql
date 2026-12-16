-- DEMO DATABASE ONLY (never the real one). Gives some groups of unnamed faces a suggested name, so the
-- group screen can be tried in a browser without the AI worker. Run once, for example:
--   psql -h 127.0.0.1 -p <port> -U postgres -d <demo database> -f backend/api/tests/demo_groups_seed.sql
-- Needs groups (face_clusters with undecided faces) and at least two people with confirmed faces; the
-- demo data has both. Groups 1-5 (by ID) get a suggestion with falling scores, in turn for the first
-- people; the rest stay without. Two faces of group 6 carry a suggestion of their own ("suggested"),
-- which still counts as undecided; one face of group 7 is refused for the person that group 1 suggests.
WITH who AS (
  SELECT p.id AS person_id, (SELECT min(f.id) FROM faces f WHERE f.person_id = p.id AND f.person_status = 'confirmed') AS face_id,
         row_number() OVER (ORDER BY p.id) AS rn
  FROM persons p WHERE p.merged_into_id IS NULL
    AND EXISTS (SELECT 1 FROM faces f WHERE f.person_id = p.id AND f.person_status = 'confirmed')),
cl AS (SELECT id, row_number() OVER (ORDER BY id) AS k FROM face_clusters WHERE model_id = (SELECT id FROM ai_models WHERE kind = 'face' AND is_active))
UPDATE face_clusters c SET match_face_id = w.face_id, match_score = (0.92 - 0.08 * cl.k)::real
FROM cl JOIN who w ON w.rn = 1 + (cl.k - 1) % (SELECT count(*) FROM who)
WHERE c.id = cl.id AND cl.k <= 5;

-- two faces of the sixth group carry their own suggestion
WITH cl AS (SELECT id, row_number() OVER (ORDER BY id) AS k FROM face_clusters),
     pick AS (SELECT f.id FROM faces f JOIN cl ON cl.id = f.cluster_id WHERE cl.k = 6 AND f.decided_by IS NULL ORDER BY f.id LIMIT 2),
     who AS (SELECT p.id FROM persons p WHERE p.merged_into_id IS NULL ORDER BY p.id LIMIT 1)
UPDATE faces SET person_id = (SELECT id FROM who), person_status = 'suggested', match_score = 0.7
WHERE id IN (SELECT id FROM pick) AND person_status = 'none';

-- one refusal on the seventh group for the person group 1 suggests
INSERT INTO face_rejections (face_id, person_id, decided_by)
SELECT (SELECT f.id FROM faces f JOIN (SELECT id, row_number() OVER (ORDER BY id) k FROM face_clusters) c ON c.id = f.cluster_id
        WHERE c.k = 7 AND f.decided_by IS NULL ORDER BY f.id LIMIT 1),
       (SELECT f.person_id FROM face_clusters g JOIN faces f ON f.id = g.match_face_id ORDER BY g.id LIMIT 1),
       (SELECT id FROM users ORDER BY id LIMIT 1)
WHERE EXISTS (SELECT 1 FROM face_clusters WHERE match_face_id IS NOT NULL)
ON CONFLICT DO NOTHING;
