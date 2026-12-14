-- Included by every test file. All data is synthetic and rolled back.
CREATE FUNCTION pg_temp.ok(p_condition boolean, p_message text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  IF p_condition IS NOT TRUE THEN RAISE EXCEPTION 'TEST FAILED: %', p_message; END IF;
END $$;

-- Fails unless the statement raises exactly this SQLSTATE.
CREATE FUNCTION pg_temp.fails(p_sql text, p_state text, p_message text) RETURNS void LANGUAGE plpgsql AS $$
DECLARE v_state text;
BEGIN
  BEGIN
    EXECUTE p_sql;
  EXCEPTION WHEN OTHERS THEN
    GET STACKED DIAGNOSTICS v_state = RETURNED_SQLSTATE;
  END;
  IF v_state IS DISTINCT FROM p_state THEN
    RAISE EXCEPTION 'TEST FAILED: % (wanted SQLSTATE %, got %)', p_message, p_state, coalesce(v_state, 'success');
  END IF;
END $$;

CREATE FUNCTION pg_temp.new_user(p_name text, p_role text DEFAULT 'member') RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO users (username, display_name, password_hash, role)
  VALUES (p_name, p_name, '$argon2id$synthetic', p_role) RETURNING id
$$;

CREATE FUNCTION pg_temp.new_asset(p_seed text, p_derived bigint DEFAULT NULL, p_replaces bigint DEFAULT NULL)
RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO assets (content_hash, byte_size, mime_type, derived_from_id, derivation_kind, replaces_id)
  VALUES (sha256(p_seed::bytea), 1000, 'image/jpeg', p_derived,
          CASE WHEN p_derived IS NOT NULL THEN 'earlier_edit' END, p_replaces) RETURNING id
$$;

CREATE FUNCTION pg_temp.new_folder(p_parent_key text, p_name text) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO folders (parent_id, parent_path, name)
  SELECT id, relative_path, p_name FROM folders WHERE path_key = p_parent_key RETURNING id
$$;

CREATE FUNCTION pg_temp.new_file(p_asset bigint, p_folder bigint, p_name text) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns)
  SELECT p_asset, id, relative_path, p_name, 1000, 1 FROM folders WHERE id = p_folder RETURNING id
$$;

CREATE FUNCTION pg_temp.new_model(p_kind text, p_version text) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO ai_models (kind, name, version) VALUES (p_kind, 'synthetic', p_version) RETURNING id
$$;

-- Unit vector along one axis.
CREATE FUNCTION pg_temp.axis(p_dims integer, p_axis integer) RETURNS vector LANGUAGE sql AS $$
  SELECT array_agg(CASE WHEN i = p_axis THEN 1 ELSE 0 END ORDER BY i)::real[]::vector
  FROM generate_series(1, p_dims) i
$$;
