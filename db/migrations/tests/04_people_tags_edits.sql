\ir helpers.sql
BEGIN;
DO $$
DECLARE u bigint; a bigint; b bigint; t bigint; t2 bigint; m bigint; mc bigint; p bigint; q bigint; s bigint;
        f1 bigint; f2 bigint; f3 bigint; f4 bigint; n bigint;
BEGIN
  u := pg_temp.new_user('member1');
  a := pg_temp.new_asset('a'); b := pg_temp.new_asset('b');
  m := pg_temp.new_model('face', '1'); mc := pg_temp.new_model('caption', '1');
  UPDATE ai_models SET is_active = true WHERE id = m;
  PERFORM pg_temp.fails($q$INSERT INTO ai_models (kind, name, version, is_active) VALUES ('face', 'synthetic', '2', true)$q$, '23505', 'one active model per kind');
  PERFORM pg_temp.fails('UPDATE app_settings SET gemini_enabled = true', '23514', 'enabling Gemini records who did it');

  -- Tags: one namespace, and decisions survive reprocessing.
  INSERT INTO tags (name) VALUES ('Beach') RETURNING id INTO t;
  INSERT INTO tags (name) VALUES ('Dog') RETURNING id INTO t2;
  PERFORM pg_temp.fails($q$INSERT INTO tags (name, kind) VALUES ('beach', 'scene')$q$, '23505', 'tag names ignore case');
  INSERT INTO asset_tags (asset_id, tag_id, source, status, model_id, confidence) VALUES (a, t, 'ai', 'auto', mc, 0.7), (a, t2, 'ai', 'auto', mc, 0.4);
  UPDATE asset_tags SET status = 'rejected', decided_by = u, decided_at = clock_timestamp() WHERE tag_id = t;
  INSERT INTO asset_tags (asset_id, tag_id, source, status, model_id, confidence) VALUES (a, t, 'ai', 'auto', mc, 0.9)
    ON CONFLICT (asset_id, tag_id) DO UPDATE SET status = 'auto', confidence = 0.9 WHERE asset_tags.decided_by IS NULL;
  PERFORM pg_temp.ok((SELECT status = 'rejected' FROM asset_tags WHERE tag_id = t), 'a rejected tag stays rejected');
  PERFORM pg_temp.fails('UPDATE asset_tags SET status = ''auto'', decided_by = NULL', '23001', 'a careless update is refused');
  PERFORM pg_temp.fails('DELETE FROM asset_tags', '23001', 'a careless delete is refused');
  DELETE FROM asset_tags WHERE decided_by IS NULL;
  UPDATE asset_tags SET status = 'confirmed', decided_by = u, decided_at = clock_timestamp() WHERE tag_id = t;
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (%s, %s, 'ai', 'auto')$q$, b, t), '23514', 'an AI tag needs its model');
  PERFORM pg_temp.fails(format($q$INSERT INTO asset_tags (asset_id, tag_id, source, status) VALUES (%s, %s, 'human', 'confirmed')$q$, b, t), '23514', 'a human tag needs a person');

  -- Faces.
  INSERT INTO persons (name, created_by) VALUES ('Person A', u) RETURNING id INTO p;
  INSERT INTO persons (name, created_by) VALUES ('Person B', u) RETURNING id INTO q;
  INSERT INTO persons (name, created_by) VALUES ('Person C', u) RETURNING id INTO s;
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding) VALUES (a, m, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 1)) RETURNING id INTO f1;
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding) VALUES (a, m, 0.5, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 2)) RETURNING id INTO f2;
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding) VALUES (b, m, 0.5, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 3)) RETURNING id INTO f3;
  INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding) VALUES (b, m, 0.1, 0.1, 0.2, 0.2, 0.9, pg_temp.axis(512, 4)) RETURNING id INTO f4;
  PERFORM pg_temp.fails(format('UPDATE faces SET x = 0.95 WHERE id = %s', f1), '23514', 'box inside the image');
  PERFORM pg_temp.fails(format('UPDATE faces SET person_id = %s, person_status = ''confirmed'' WHERE id = %s', p, f1), '23514', 'a name needs a person to confirm it');
  UPDATE faces SET person_id = p, person_status = 'confirmed', decided_by = u, decided_at = clock_timestamp() WHERE id = f1;
  PERFORM pg_temp.fails(format('UPDATE faces SET person_id = %s WHERE id = %s', q, f1), '23001', 'a confirmed name is protected');
  UPDATE faces SET embedding = pg_temp.axis(512, 5), detection_score = 0.8 WHERE id = f1;   -- reprocessing in place
  PERFORM pg_temp.ok((SELECT person_id = p AND person_status = 'confirmed' FROM faces WHERE id = f1), 'reprocessing keeps the name');
  PERFORM pg_temp.fails(format('DELETE FROM faces WHERE id = %s', f1), '23001', 'a named face cannot be deleted');
  INSERT INTO face_rejections VALUES (f2, q, u), (f3, p, u);
  PERFORM pg_temp.fails(format('UPDATE faces SET person_id = %s, person_status = ''suggested'' WHERE id = %s', q, f2), '23514', 'a rejected name is not suggested again');
  PERFORM pg_temp.fails(format('DELETE FROM faces WHERE id = %s', f2), '23001', 'a face with a rejection cannot be deleted');
  UPDATE faces SET person_id = p, person_status = 'suggested', match_score = 0.6 WHERE id = f2;
  UPDATE faces SET person_id = q, person_status = 'confirmed', decided_by = u, decided_at = clock_timestamp() WHERE id = f3;
  UPDATE faces SET person_id = p, person_status = 'suggested', match_score = 0.6 WHERE id = f4;

  -- Merge A into B, then B into C: names move, rejections still hold, pointers stay flat.
  PERFORM merge_persons(p, q);
  PERFORM pg_temp.ok((SELECT person_id = q AND person_status = 'confirmed' AND decided_by = u FROM faces WHERE id = f1), 'confirmed face moves');
  PERFORM pg_temp.ok((SELECT person_status = 'none' FROM faces WHERE id = f2), 'a suggestion ruled out by a rejection is dropped');
  PERFORM pg_temp.ok((SELECT person_id = q AND person_status = 'confirmed' FROM faces WHERE id = f3)
    AND NOT EXISTS (SELECT 1 FROM face_rejections WHERE face_id = f3), 'a confirmation beats a rejection of the same person');
  PERFORM pg_temp.ok((SELECT person_id = q AND person_status = 'suggested' FROM faces WHERE id = f4), 'other suggestions move');
  PERFORM pg_temp.fails(format('UPDATE faces SET person_id = %s, person_status = ''suggested'' WHERE id = %s', p, f4), '23514', 'a merged person cannot be used');
  PERFORM pg_temp.fails(format('SELECT merge_persons(%s, %s)', p, s), '23514', 'a merged person cannot merge again');
  PERFORM merge_persons(q, s);
  PERFORM pg_temp.ok((SELECT merged_into_id = s FROM persons WHERE id = p), 'merge pointers stay flat');

  -- Vector search uses the halfvec expression.
  SELECT id INTO n FROM faces WHERE person_status = 'confirmed'
    ORDER BY embedding::halfvec(512) <=> pg_temp.axis(512, 3)::halfvec(512) LIMIT 1;
  PERFORM pg_temp.ok(n = f3, 'nearest face');

  -- Descriptions and questions.
  INSERT INTO asset_descriptions (asset_id, source, language, body, status, decided_by, decided_at) VALUES (a, 'human', 'en', 'Synthetic', 'confirmed', u, clock_timestamp());
  INSERT INTO asset_descriptions (asset_id, source, model_id, language, body, status) VALUES (a, 'ai', mc, 'en', 'Synthetic caption', 'auto');
  PERFORM pg_temp.fails($q$UPDATE asset_descriptions SET body = 'x'$q$, '23001', 'a human description is protected');
  INSERT INTO ai_questions (origin, kind, asset_id, face_id, question, dedupe_key) VALUES ('ai', 'person', a, f2, 'Who is this?', 'face:' || f2);
  PERFORM pg_temp.fails(format($q$INSERT INTO ai_questions (origin, kind, asset_id, face_id, question, dedupe_key) VALUES ('ai', 'person', %s, %s, 'Who?', 'face:%s')$q$, a, f2, f2), '23505', 'a question is asked once');
  PERFORM pg_temp.fails($q$INSERT INTO ai_facts (statement) VALUES ('x')$q$, '23502', 'a fact needs a person');

  -- Edit history.
  INSERT INTO photo_edit_history (asset_id, version, operations, created_by) VALUES (a, 1, '[{"op": "rotate", "degrees": 90}]', u);
  PERFORM pg_temp.fails(format($q$INSERT INTO photo_edit_history (asset_id, version, operations, created_by) VALUES (%s, 1, '[]', %s)$q$, a, u), '23505', 'stale edit version');
  PERFORM pg_temp.fails(format($q$INSERT INTO photo_edit_history (asset_id, version, operations, created_by) VALUES (%s, 3, '[]', %s)$q$, a, u), '23505', 'skipped edit version');
  PERFORM pg_temp.fails($q$UPDATE photo_edit_history SET operations = '[]'$q$, '23001', 'edit history is append-only');

  -- Carry-forward copies decisions, not guesses, and can be repeated.
  INSERT INTO user_asset_state (user_id, asset_id, rating) VALUES (u, a, 5);
  INSERT INTO asset_locations (asset_id, source, lat, lon, status, decided_by, decided_at) VALUES (a, 'exif_gps', 5, 5, 'rejected', u, clock_timestamp());
  n := pg_temp.new_asset('a2', p_replaces => a);
  PERFORM carry_forward_user_data(a, n);
  PERFORM carry_forward_user_data(a, n);
  PERFORM pg_temp.ok((SELECT count(*) = 1 FROM asset_tags WHERE asset_id = n AND status = 'confirmed'), 'tag carried over');
  PERFORM pg_temp.ok((SELECT rating = 5 FROM user_asset_state WHERE asset_id = n), 'rating carried over');
  PERFORM pg_temp.ok((SELECT count(*) = 1 FROM asset_descriptions WHERE asset_id = n), 'only the human description');
  PERFORM pg_temp.ok((SELECT lat IS NULL FROM assets WHERE id = n)
    AND EXISTS (SELECT 1 FROM asset_locations WHERE asset_id = n AND status = 'rejected'), 'rejected GPS stays rejected');

  DELETE FROM asset_descriptions WHERE source = 'ai';
END $$;
ROLLBACK;
