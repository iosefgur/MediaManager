-- Undo. File operations are undone in batches by a NAS job (fs_batches); edits are undone from a
-- journal of the rows they changed (changes). Redo of a file batch is the undo of its undo batch;
-- redo of an edit is the client sending the same request again. docs/architecture.md "Undo".

-- ---------------------------------------------------------------- File batches

-- One batch per moveFiles request, per createFolder, and per undo. An undo batch reverses the done
-- operations of `undoes_id`; undoing an undo batch is redo.
CREATE TABLE fs_batches (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  action        text NOT NULL CHECK (action IN ('move', 'create_folder', 'undo')),
  undoes_id     bigint REFERENCES fs_batches ON DELETE CASCADE,
  job_id        bigint UNIQUE REFERENCES jobs ON DELETE SET NULL,
  requested_by  bigint NOT NULL REFERENCES users,
  created_at    timestamptz NOT NULL DEFAULT now(),
  CHECK ((action = 'undo') = (undoes_id IS NOT NULL)),
  CHECK (undoes_id <> id)
);
CREATE INDEX fs_batches_recent ON fs_batches (id DESC) INCLUDE (created_at);
CREATE INDEX fs_batches_undoes ON fs_batches (undoes_id) WHERE undoes_id IS NOT NULL;

ALTER TABLE fs_operations
  ADD COLUMN batch_id bigint REFERENCES fs_batches ON DELETE CASCADE,
  ADD COLUMN undoes_id bigint REFERENCES fs_operations ON DELETE CASCADE;

-- Existing operations: one batch per move job (or per operation without a job), one per folder.
DO $$
DECLARE r record; v bigint;
BEGIN
  FOR r IN
    SELECT min(o.id) AS first_id, array_agg(o.id) AS ids, min(o.operation) AS operation,
           min(o.job_id) AS job_id, min(o.requested_by) AS requested_by, min(o.created_at) AS created_at
    FROM fs_operations o WHERE o.operation <> 'create_file'
    GROUP BY CASE WHEN o.operation = 'move_file' AND o.job_id IS NOT NULL THEN 'job:' || o.job_id
                  ELSE 'op:' || o.id END
    ORDER BY 1
  LOOP
    INSERT INTO fs_batches (action, job_id, requested_by, created_at)
    VALUES (CASE r.operation WHEN 'move_file' THEN 'move' ELSE 'create_folder' END,
            r.job_id, r.requested_by, r.created_at)
    RETURNING id INTO v;
    UPDATE fs_operations SET batch_id = v WHERE id = ANY (r.ids);
  END LOOP;
END $$;

ALTER TABLE fs_operations DROP CONSTRAINT fs_operations_operation_check;
ALTER TABLE fs_operations ADD CONSTRAINT fs_operations_operation_check
  CHECK (operation IN ('move_file', 'create_file', 'create_folder', 'delete_folder'));
ALTER TABLE fs_operations DROP CONSTRAINT fs_operations_check1;
ALTER TABLE fs_operations ADD CONSTRAINT fs_operations_hash_check
  CHECK (operation IN ('create_folder', 'delete_folder') OR content_hash IS NOT NULL);
-- The codes of FileOperation.error_code in docs/openapi.yaml.
ALTER TABLE fs_operations DROP CONSTRAINT fs_operations_error_code_check;
ALTER TABLE fs_operations ADD CONSTRAINT fs_operations_error_code_check
  CHECK (error_code IN ('destination_exists', 'source_missing', 'source_changed', 'io_error',
                        'folder_not_empty', 'folder_missing'));
-- Derived files are never undone (that would delete a photo); everything else has a batch.
ALTER TABLE fs_operations ADD CONSTRAINT fs_operations_batch_check
  CHECK ((operation = 'create_file') = (batch_id IS NULL));
-- The app deletes a folder only to undo its own creation of it.
ALTER TABLE fs_operations ADD CONSTRAINT fs_operations_delete_folder_check
  CHECK (operation <> 'delete_folder' OR undoes_id IS NOT NULL);
-- An operation is undone at most once (a failed attempt may be tried again).
CREATE UNIQUE INDEX fs_operations_undone_once ON fs_operations (undoes_id) WHERE status <> 'failed';
CREATE INDEX fs_operations_batch ON fs_operations (batch_id, id);

-- Fills batch_id when the caller left it out: the batch of the job, or a new one. Checks that an
-- undo operation is the exact reverse of a done operation of the batch being undone.
CREATE FUNCTION fs_operations_batch() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE b fs_batches; t fs_operations; v_reverse boolean;
BEGIN
  IF NEW.operation = 'create_file' THEN
    RETURN NEW;
  END IF;
  IF NEW.batch_id IS NULL AND NEW.job_id IS NOT NULL THEN
    SELECT id INTO NEW.batch_id FROM fs_batches WHERE job_id = NEW.job_id;
  END IF;
  IF NEW.batch_id IS NULL THEN
    IF NEW.undoes_id IS NOT NULL OR NEW.operation NOT IN ('move_file', 'create_folder') THEN
      RAISE EXCEPTION 'an undo operation needs its batch' USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO fs_batches (action, job_id, requested_by)
    VALUES (CASE NEW.operation WHEN 'move_file' THEN 'move' ELSE 'create_folder' END,
            NEW.job_id, NEW.requested_by)
    RETURNING id INTO NEW.batch_id;
  END IF;
  SELECT * INTO b FROM fs_batches WHERE id = NEW.batch_id;
  IF NOT FOUND THEN
    RETURN NEW;                                   -- the foreign key reports it
  END IF;
  IF (b.action = 'undo') <> (NEW.undoes_id IS NOT NULL)
     OR (b.action = 'move' AND NEW.operation <> 'move_file')
     OR (b.action = 'create_folder' AND NEW.operation <> 'create_folder') THEN
    RAISE EXCEPTION 'operation % does not belong in a % batch', NEW.operation, b.action
      USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.undoes_id IS NOT NULL THEN
    SELECT * INTO t FROM fs_operations WHERE id = NEW.undoes_id;
    v_reverse := CASE t.operation
      WHEN 'move_file' THEN NEW.operation = 'move_file' AND NEW.source_path = t.dest_path
                            AND NEW.dest_path = t.source_path AND NEW.content_hash = t.content_hash
      WHEN 'create_folder' THEN NEW.operation = 'delete_folder' AND NEW.dest_path = t.dest_path
      WHEN 'delete_folder' THEN NEW.operation = 'create_folder' AND NEW.dest_path = t.dest_path
      ELSE false END;
    IF t.id IS NULL OR t.status <> 'done' OR t.batch_id IS DISTINCT FROM b.undoes_id
       OR v_reverse IS NOT TRUE THEN
      RAISE EXCEPTION 'operation is not the reverse of done operation % in batch %', NEW.undoes_id, b.undoes_id
        USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER fs_operations_batch BEFORE INSERT ON fs_operations
  FOR EACH ROW EXECUTE FUNCTION fs_operations_batch();

INSERT INTO job_types VALUES ('undo_file_batch', 'nas', 90, 3, 120);

-- ---------------------------------------------------------------- Edits

-- Deleted sets and saved views stay for 30 days, so the deletion can be undone. Every read must
-- add `deleted_at IS NULL`.
ALTER TABLE sets ADD COLUMN deleted_at timestamptz, ADD COLUMN deleted_by bigint REFERENCES users,
  ADD CONSTRAINT sets_deleted_check CHECK ((deleted_at IS NULL) = (deleted_by IS NULL));
ALTER TABLE saved_views ADD COLUMN deleted_at timestamptz, ADD COLUMN deleted_by bigint REFERENCES users,
  ADD CONSTRAINT saved_views_deleted_check CHECK ((deleted_at IS NULL) = (deleted_by IS NULL));
CREATE INDEX sets_deleted ON sets (deleted_at) WHERE deleted_at IS NOT NULL;
CREATE INDEX saved_views_deleted ON saved_views (deleted_at) WHERE deleted_at IS NOT NULL;

-- One row per undoable edit; the id is the edit's audit_log row. Kept 30 days.
--   asset_tags         bulkSetTags; rows journalled in asset_tag_changes
--   set_items          changeSetItems on set entity_id; rows journalled in set_item_changes
--   bulk_location      bulkSetLocation; its rows carry asset_locations.batch_id = id
--   set_delete, saved_view_delete   deleteSet, deleteSavedView of entity_id
CREATE TABLE changes (
  id            bigint PRIMARY KEY REFERENCES audit_log,
  user_id       bigint NOT NULL REFERENCES users,
  kind          text NOT NULL
                CHECK (kind IN ('asset_tags', 'set_items', 'bulk_location', 'set_delete', 'saved_view_delete')),
  entity_id     bigint,
  created_at    timestamptz NOT NULL DEFAULT now(),
  undone_at     timestamptz,
  undone_by     bigint REFERENCES users,
  undo_matched  integer,                        -- rows the change made
  undo_changed  integer,                        -- of those, rows put back (the rest changed since)
  CHECK ((kind IN ('set_items', 'set_delete', 'saved_view_delete')) = (entity_id IS NOT NULL)),
  CHECK ((undone_at IS NULL) = (undone_by IS NULL)),
  CHECK ((undone_at IS NULL) = (undo_matched IS NULL)),
  CHECK ((undone_at IS NULL) = (undo_changed IS NULL)),
  CHECK (undo_changed <= undo_matched)
);
CREATE INDEX changes_created ON changes (created_at);

-- before: the row before the change, NULL if there was none. after: the row the change left, NULL
-- if it deleted it. Only rows the change really changed are journalled.
CREATE TABLE asset_tag_changes (
  change_id  bigint NOT NULL REFERENCES changes ON DELETE CASCADE,
  asset_id   bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  tag_id     bigint NOT NULL REFERENCES tags ON DELETE CASCADE,
  before     jsonb,
  after      jsonb,
  PRIMARY KEY (change_id, asset_id, tag_id)
);
CREATE TABLE set_item_changes (
  change_id  bigint NOT NULL REFERENCES changes ON DELETE CASCADE,
  set_id     bigint NOT NULL REFERENCES sets ON DELETE CASCADE,
  asset_id   bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  before     jsonb,
  after      jsonb,
  PRIMARY KEY (change_id, set_id, asset_id)
);

-- Called by the API after writing the audit row and before changing anything. Until the end of
-- the transaction, changes to asset_tags and set_items are journalled under this id.
CREATE FUNCTION start_change(p_audit_id bigint, p_kind text, p_entity_id bigint DEFAULT NULL)
RETURNS bigint LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO changes (id, user_id, kind, entity_id)
  SELECT id, user_id, p_kind, p_entity_id FROM audit_log WHERE id = p_audit_id;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'no audit row %', p_audit_id USING ERRCODE = 'foreign_key_violation';
  END IF;
  PERFORM set_config('mm.change_id', p_audit_id::text, true);
  RETURN p_audit_id;
END $$;

-- If one change touches a row twice, the first `before` and the last `after` are kept.
CREATE FUNCTION journal_row() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_change bigint := current_setting('mm.change_id')::bigint;
        v_old jsonb; v_new jsonb; v_key jsonb;
BEGIN
  IF TG_OP = 'UPDATE' AND OLD IS NOT DISTINCT FROM NEW THEN
    RETURN NULL;
  END IF;
  IF TG_OP <> 'INSERT' THEN v_old := to_jsonb(OLD); END IF;
  IF TG_OP <> 'DELETE' THEN v_new := to_jsonb(NEW); END IF;
  v_key := coalesce(v_new, v_old);
  IF TG_TABLE_NAME = 'asset_tags' THEN
    INSERT INTO asset_tag_changes (change_id, asset_id, tag_id, before, after)
    VALUES (v_change, (v_key ->> 'asset_id')::bigint, (v_key ->> 'tag_id')::bigint, v_old, v_new)
    ON CONFLICT (change_id, asset_id, tag_id) DO UPDATE SET after = EXCLUDED.after;
  ELSE
    INSERT INTO set_item_changes (change_id, set_id, asset_id, before, after)
    VALUES (v_change, (v_key ->> 'set_id')::bigint, (v_key ->> 'asset_id')::bigint, v_old, v_new)
    ON CONFLICT (change_id, set_id, asset_id) DO UPDATE SET after = EXCLUDED.after;
  END IF;
  RETURN NULL;
END $$;
-- Depth 0 only: the undo itself (in a trigger) and cascades are not journalled.
CREATE TRIGGER asset_tags_journal AFTER INSERT OR UPDATE OR DELETE ON asset_tags
  FOR EACH ROW WHEN (pg_trigger_depth() = 0 AND coalesce(current_setting('mm.change_id', true), '') <> '')
  EXECUTE FUNCTION journal_row();
CREATE TRIGGER set_items_journal AFTER INSERT OR UPDATE OR DELETE ON set_items
  FOR EACH ROW WHEN (pg_trigger_depth() = 0 AND coalesce(current_setting('mm.change_id', true), '') <> '')
  EXECUTE FUNCTION journal_row();

-- Undo runs when undone_at is set: UPDATE changes SET undone_at = now(), undone_by = $user
-- WHERE id = $id AND undone_at IS NULL RETURNING undo_matched, undo_changed.
-- A row is put back only if it is still exactly as the change left it; rows changed since are
-- kept and counted as skipped. Putting back restores the earlier row as it was, with its source,
-- status, decided_by and decided_at: a person's confirmation comes back as that person's, an AI
-- suggestion as a suggestion, and a tag that did not exist is deleted. This runs inside a trigger,
-- so the *_protect triggers (depth 0 only) allow it.
CREATE FUNCTION undo_change() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE m integer := 0; c integer := 0; n integer;
BEGIN
  IF OLD.undone_at IS NOT NULL OR NEW.undone_at IS NULL THEN
    RAISE EXCEPTION 'a change can only be marked undone, once (%)', OLD.id USING ERRCODE = 'restrict_violation';
  END IF;
  CASE NEW.kind
  WHEN 'asset_tags' THEN
    PERFORM 1 FROM asset_tags t JOIN asset_tag_changes j USING (asset_id, tag_id)
    WHERE j.change_id = NEW.id ORDER BY t.asset_id, t.tag_id FOR UPDATE OF t;
    SELECT count(*) INTO m FROM asset_tag_changes WHERE change_id = NEW.id;
    DELETE FROM asset_tags t USING asset_tag_changes j
    WHERE j.change_id = NEW.id AND j.before IS NULL AND j.after IS NOT NULL
      AND t.asset_id = j.asset_id AND t.tag_id = j.tag_id
      AND t IS NOT DISTINCT FROM jsonb_populate_record(NULL::asset_tags, j.after);
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    UPDATE asset_tags t
    SET source = b.source, status = b.status, model_id = b.model_id, confidence = b.confidence,
        decided_by = b.decided_by, decided_at = b.decided_at, created_at = b.created_at
    FROM asset_tag_changes j, jsonb_populate_record(NULL::asset_tags, j.before) b
    WHERE j.change_id = NEW.id AND j.before IS NOT NULL AND j.after IS NOT NULL
      AND t.asset_id = j.asset_id AND t.tag_id = j.tag_id
      AND t IS NOT DISTINCT FROM jsonb_populate_record(NULL::asset_tags, j.after);
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    INSERT INTO asset_tags
    SELECT b.* FROM asset_tag_changes j, jsonb_populate_record(NULL::asset_tags, j.before) b
    WHERE j.change_id = NEW.id AND j.before IS NOT NULL AND j.after IS NULL
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
  WHEN 'set_items' THEN
    PERFORM 1 FROM set_items t JOIN set_item_changes j USING (set_id, asset_id)
    WHERE j.change_id = NEW.id ORDER BY t.set_id, t.asset_id FOR UPDATE OF t;
    SELECT count(*) INTO m FROM set_item_changes WHERE change_id = NEW.id;
    DELETE FROM set_items t USING set_item_changes j
    WHERE j.change_id = NEW.id AND j.before IS NULL AND j.after IS NOT NULL
      AND t.set_id = j.set_id AND t.asset_id = j.asset_id
      AND t IS NOT DISTINCT FROM jsonb_populate_record(NULL::set_items, j.after);
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    UPDATE set_items t SET position = b.position, added_by = b.added_by, added_at = b.added_at
    FROM set_item_changes j, jsonb_populate_record(NULL::set_items, j.before) b
    WHERE j.change_id = NEW.id AND j.before IS NOT NULL AND j.after IS NOT NULL
      AND t.set_id = j.set_id AND t.asset_id = j.asset_id
      AND t IS NOT DISTINCT FROM jsonb_populate_record(NULL::set_items, j.after);
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    INSERT INTO set_items
    SELECT b.* FROM set_item_changes j, jsonb_populate_record(NULL::set_items, j.before) b
    WHERE j.change_id = NEW.id AND j.before IS NOT NULL AND j.after IS NULL
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
  WHEN 'bulk_location' THEN
    -- The bulk change only inserts human rows and rejects GPS rows, all with its batch_id.
    SELECT count(*) INTO m FROM asset_locations WHERE batch_id = NEW.id;
    UPDATE asset_locations SET status = 'retracted', decided_at = now()
    WHERE batch_id = NEW.id AND source = 'human' AND status = 'confirmed';
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
    UPDATE asset_locations SET status = 'auto', decided_by = NULL, decided_at = NULL
    WHERE batch_id = NEW.id AND source IN ('exif_gps', 'xmp') AND status = 'rejected';
    GET DIAGNOSTICS n = ROW_COUNT; c := c + n;
  WHEN 'set_delete' THEN
    m := 1;
    UPDATE sets SET deleted_at = NULL, deleted_by = NULL WHERE id = NEW.entity_id AND deleted_at IS NOT NULL;
    GET DIAGNOSTICS c = ROW_COUNT;
  WHEN 'saved_view_delete' THEN
    m := 1;
    UPDATE saved_views SET deleted_at = NULL, deleted_by = NULL WHERE id = NEW.entity_id AND deleted_at IS NOT NULL;
    GET DIAGNOSTICS c = ROW_COUNT;
  END CASE;
  NEW.undo_matched := m;
  NEW.undo_changed := c;
  RETURN NEW;
END $$;
CREATE TRIGGER changes_undo BEFORE UPDATE ON changes FOR EACH ROW EXECUTE FUNCTION undo_change();
