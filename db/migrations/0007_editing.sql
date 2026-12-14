-- Non-destructive edit history, and carrying people's work over when a file's content changes.

-- Append-only. The highest version is current; undoing everything appends an empty list.
CREATE TABLE photo_edit_history (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  asset_id        bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  version         integer NOT NULL CHECK (version >= 1),
  schema_version  integer NOT NULL DEFAULT 1,   -- format of operations
  operations      jsonb NOT NULL CHECK (jsonb_typeof(operations) = 'array'),
  created_by      bigint NOT NULL REFERENCES users,
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (asset_id, version)
);

-- A stale or duplicate version fails with unique_violation: the API answers 409.
CREATE FUNCTION photo_edit_next_version() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_current integer;
BEGIN
  SELECT coalesce(max(version), 0) INTO v_current FROM photo_edit_history WHERE asset_id = NEW.asset_id;
  IF NEW.version <> v_current + 1 THEN
    RAISE EXCEPTION 'edit version % does not follow current version %', NEW.version, v_current
      USING ERRCODE = 'unique_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER photo_edit_next_version BEFORE INSERT ON photo_edit_history
  FOR EACH ROW EXECUTE FUNCTION photo_edit_next_version();
CREATE TRIGGER photo_edit_append_only BEFORE UPDATE OR DELETE ON photo_edit_history
  FOR EACH ROW WHEN (pg_trigger_depth() = 0) EXECUTE FUNCTION forbid_change();

-- When a path starts to hold newly created content (an earlier edit or an outside overwrite), copy
-- what people entered for the old content. Call it in the transaction that creates the new asset,
-- before its own metadata is stored, so a rejected GPS position stays rejected.
-- Faces and edits are not copied: a crop moves the boxes.
CREATE FUNCTION carry_forward_user_data(p_from bigint, p_to bigint) RETURNS void LANGUAGE plpgsql AS $$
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
END $$;
