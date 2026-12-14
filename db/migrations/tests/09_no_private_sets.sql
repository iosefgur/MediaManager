\ir helpers.sql
BEGIN;
DO $$
DECLARE u bigint; v bigint; s bigint; sv bigint;
BEGIN
  u := pg_temp.new_user('member1');
  v := pg_temp.new_user('member2');

  -- Sets have no visibility any more.
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM information_schema.columns
    WHERE table_name = 'sets' AND column_name = 'visibility'), 'sets.visibility is gone');
  PERFORM pg_temp.fails(format($q$INSERT INTO sets (owner_id, name, visibility) VALUES (%s, 'x', 'private')$q$, u),
    '42703', 'a set cannot be made private');
  INSERT INTO sets (owner_id, name) VALUES (u, 'Trip') RETURNING id INTO s;
  UPDATE sets SET name = 'Trip 2', description = 'by another member' WHERE id = s;
  PERFORM pg_temp.ok((SELECT revision = 2 FROM sets WHERE id = s), 'set revisions still count');
  INSERT INTO set_items (set_id, asset_id, position, added_by) VALUES (s, pg_temp.new_asset('a'), 1, v);
  UPDATE sets SET deleted_at = now(), deleted_by = v WHERE id = s;
  PERFORM pg_temp.ok((SELECT deleted_by = v FROM sets WHERE id = s), 'another member deletes it');

  -- Saved views keep their visibility.
  INSERT INTO saved_views (owner_id, name, filter) VALUES (u, 'Summer', '{}') RETURNING id INTO sv;
  PERFORM pg_temp.ok((SELECT visibility = 'private' FROM saved_views WHERE id = sv), 'saved views are private by default');
  PERFORM pg_temp.fails(format($q$UPDATE saved_views SET visibility = 'public' WHERE id = %s$q$, sv),
    '23514', 'saved views keep the visibility check');
END $$;
ROLLBACK;
