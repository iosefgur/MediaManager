\ir helpers.sql
BEGIN;
-- A vector at a chosen cosine from axis p_axis (the rest along p_other).
CREATE FUNCTION pg_temp.near(p_axis integer, p_cos real, p_other integer) RETURNS vector LANGUAGE sql AS $$
  SELECT array_agg(CASE i WHEN p_axis THEN p_cos WHEN p_other THEN sqrt(1 - p_cos * p_cos) ELSE 0 END ORDER BY i)::real[]::vector
  FROM generate_series(1, 512) i
$$;
CREATE FUNCTION pg_temp.new_face(p_asset bigint, p_model bigint, p_embedding vector, p_cluster bigint DEFAULT NULL,
                                 p_person bigint DEFAULT NULL, p_user bigint DEFAULT NULL) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, cluster_id, person_id, person_status,
                     decided_by, decided_at)
  VALUES (p_asset, p_model, 0.1, 0.1, 0.2, 0.2, 0.9, p_embedding, p_cluster, p_person,
          CASE WHEN p_person IS NULL THEN 'none' ELSE 'confirmed' END, p_user,
          CASE WHEN p_user IS NOT NULL THEN clock_timestamp() END) RETURNING id
$$;
CREATE FUNCTION pg_temp.suggested(p_cluster bigint) RETURNS bigint LANGUAGE sql AS $$
  SELECT f.person_id FROM face_clusters c JOIN faces f ON f.id = c.match_face_id AND f.person_status = 'confirmed'
  WHERE c.id = p_cluster
$$;
DO $$
DECLARE u bigint; m bigint; a bigint[]; pa bigint; pb bigint; fa bigint; fb bigint; c1 bigint; c2 bigint; f bigint[]; s real; j bigint; t uuid; due timestamptz;
BEGIN
  u := pg_temp.new_user('member1');
  PERFORM pg_temp.ok((SELECT priority FROM job_types WHERE job_type = 'suggest_people')
    > (SELECT priority FROM job_types WHERE job_type = 'make_previews'), 'suggest_people goes before previews');
  -- Refreshing all groups: one live job, started 20 seconds after the first request, also after a run.
  j := queue_group_suggestions(u);
  SELECT run_after INTO due FROM jobs WHERE id = j;
  PERFORM pg_temp.ok(due > now(), 'it waits for more decisions');
  PERFORM pg_temp.ok(queue_group_suggestions(u) = j AND (SELECT run_after = due FROM jobs WHERE id = j), 'one job, not put off again');
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM claim_jobs('nas', '{suggest_groups}', 1)), 'not claimed before');
  UPDATE jobs SET run_after = now() - interval '1 second' WHERE id = j;
  SELECT lease_token INTO t FROM claim_jobs('nas', '{suggest_people,suggest_groups}', 1);
  PERFORM pg_temp.ok(t IS NOT NULL AND queue_group_suggestions(u) = j, 'a request while it runs');
  PERFORM pg_temp.ok(finish_job(j, t) = 'finished', 'the run ends');
  PERFORM pg_temp.ok((SELECT status = 'queued' AND run_after > now() FROM jobs WHERE id = j), 'and runs once more, later');

  m := use_ai_model('face', 'local', 'synthetic-face', 'v1');
  SELECT array_agg(pg_temp.new_asset('photo ' || i) ORDER BY i) INTO a FROM generate_series(1, 12) i;
  INSERT INTO persons (name, created_by) VALUES ('Person A', u) RETURNING id INTO pa;
  INSERT INTO persons (name, created_by) VALUES ('Person B', u) RETURNING id INTO pb;
  INSERT INTO face_clusters (model_id) VALUES (m) RETURNING id INTO c1;
  INSERT INTO face_clusters (model_id) VALUES (m) RETURNING id INTO c2;
  SELECT array_agg(pg_temp.new_face(a[i], m, pg_temp.near(1, 1, 2), c1) ORDER BY i) INTO f FROM generate_series(1, 4) i;
  PERFORM pg_temp.new_face(a[i], m, pg_temp.axis(512, 9), c2) FROM generate_series(5, 6) i;

  PERFORM pg_temp.ok(suggest_face_clusters(0.5) = 0, 'nobody confirmed, nothing suggested');
  fa := pg_temp.new_face(a[10], m, pg_temp.near(1, 0.9, 3), NULL, pa, u);
  fb := pg_temp.new_face(a[11], m, pg_temp.near(1, 0.7, 4), NULL, pb, u);
  PERFORM pg_temp.ok(suggest_face_clusters(0.5) = 1, 'one group changed');
  SELECT match_score INTO s FROM face_clusters WHERE id = c1;
  PERFORM pg_temp.ok(pg_temp.suggested(c1) = pa AND abs(s - 0.9) < 0.01, 'the nearest person, with the similarity');
  PERFORM pg_temp.ok(pg_temp.suggested(c2) IS NULL, 'a group that looks like nobody gets no name');
  PERFORM pg_temp.ok(suggest_face_clusters(0.5) = 0, 'repeating changes nothing');
  PERFORM pg_temp.ok(suggest_face_clusters(0.95) = 1 AND pg_temp.suggested(c1) IS NULL, 'the threshold holds and clears');
  PERFORM suggest_face_clusters(0.5);

  -- A face that becomes suggested stays an undecided member of its group.
  UPDATE faces SET person_id = pa, person_status = 'suggested', match_score = 0.9 WHERE id = ANY (f[1:3]);
  PERFORM pg_temp.ok((SELECT count(*) = 4 FROM faces WHERE cluster_id = c1 AND decided_by IS NULL), 'suggested faces stay in the group');
  PERFORM pg_temp.ok(suggest_face_clusters(0.5) = 0, 'and change nothing for the group');

  -- "No": the next person is offered; the answer outlives a regrouping.
  UPDATE faces SET person_id = NULL, person_status = 'none', match_score = NULL WHERE id = ANY (f[1:3]);
  INSERT INTO face_rejections (face_id, person_id, decided_by) SELECT x, pa, u FROM unnest(f) x;
  PERFORM pg_temp.ok(suggest_face_clusters(0.5, c1) = 1 AND pg_temp.suggested(c1) = pb, 'the next best after a refusal');
  DELETE FROM face_clusters;
  INSERT INTO face_clusters (model_id) VALUES (m) RETURNING id INTO c1;
  UPDATE faces SET cluster_id = c1 WHERE id = ANY (f);
  PERFORM pg_temp.new_face(a[7], m, pg_temp.near(1, 1, 2), c1);
  PERFORM suggest_face_clusters(0.5);
  PERFORM pg_temp.ok(pg_temp.suggested(c1) = pb, 'the refused person does not return after regrouping');
  -- One refusal in a larger group does not bar the person (here 1 of 5).
  DELETE FROM face_rejections WHERE face_id <> f[1];
  PERFORM suggest_face_clusters(0.5);
  PERFORM pg_temp.ok(pg_temp.suggested(c1) = pa, 'a single refused face does not bar the person');
  DELETE FROM face_rejections;

  -- Somebody already named on the photos of the group is not in the group.
  PERFORM pg_temp.new_face(a[i], m, pg_temp.axis(512, 20), NULL, pa, u) FROM generate_series(1, 2) i;
  PERFORM suggest_face_clusters(0.5);
  PERFORM pg_temp.ok(pg_temp.suggested(c1) = pb, 'a person confirmed on the same photos is not suggested');

  -- Merging needs no refresh; a face that is no longer confirmed suggests nobody.
  PERFORM merge_persons(pb, pa);
  PERFORM pg_temp.ok(pg_temp.suggested(c1) = pa, 'a merge is followed at once');
  UPDATE faces SET person_id = NULL, person_status = 'ignored', decided_at = clock_timestamp() WHERE id = fb;
  PERFORM pg_temp.ok(pg_temp.suggested(c1) IS NULL, 'a cleared face suggests nobody');
END $$;
ROLLBACK;
