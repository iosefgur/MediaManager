-- Two file roots. The NAS library is a read-only source until the user approves NAS writes;
-- everything the app creates (derived files from external editors, later generative edits) is
-- stored on the server's own disk, in the output folder (MM_OUTPUT_ROOT/files), mirroring the
-- folder of the photo it was made from. docs/architecture.md "Two roots".
--
--   library  a file in the NAS photo library (MM_LIBRARY_ROOT)
--   local    a file the app created, stored under MM_OUTPUT_ROOT/files ("Saved on this PC")
--
-- Both roots share the `folders` rows: a local file at files/2015/07/x.jpg belongs to the folder
-- 2015/07, so it is shown, filtered and counted with the photos of that folder.

-- ---------------------------------------------------------------- asset_files

ALTER TABLE asset_files ADD COLUMN root text NOT NULL DEFAULT 'library'
  CONSTRAINT asset_files_root_check CHECK (root IN ('library', 'local'));

-- One row per path in each root. A name may exist in both roots (somebody may later put a file of
-- that name on the NAS); the API avoids such names when it creates a file.
ALTER TABLE asset_files DROP CONSTRAINT asset_files_path_key_key;
ALTER TABLE asset_files ADD CONSTRAINT asset_files_root_path_key UNIQUE (root, path_key);

-- The app never writes into an `[Originals]` folder, so a local file is always visible.
ALTER TABLE asset_files ADD CONSTRAINT asset_files_local_visible_check
  CHECK (root = 'library' OR NOT in_originals);

-- Folder totals split by root.
DROP INDEX asset_files_folder_present;
CREATE INDEX asset_files_folder_present ON asset_files (folder_id) INCLUDE (byte_size, root)
  WHERE status = 'present';
-- The scan of the local root, and later the list of files to move to the NAS.
CREATE INDEX asset_files_local ON asset_files (id) WHERE root = 'local';

-- ---------------------------------------------------------------- scan_issues

ALTER TABLE scan_issues ADD COLUMN root text NOT NULL DEFAULT 'library'
  CONSTRAINT scan_issues_root_check CHECK (root IN ('library', 'local'));

-- ---------------------------------------------------------------- fs_operations

-- The roots of source_path and dest_path. source_root means nothing when source_path is null.
-- Defaults keep library-only callers unchanged.
ALTER TABLE fs_operations
  ADD COLUMN source_root text NOT NULL DEFAULT 'library'
    CONSTRAINT fs_operations_source_root_check CHECK (source_root IN ('library', 'local')),
  ADD COLUMN dest_root text NOT NULL DEFAULT 'library'
    CONSTRAINT fs_operations_dest_root_check CHECK (dest_root IN ('library', 'local'));
-- For now only derived files are created on the local disk; moves, renames and folders happen in
-- the library only, so they never touch a local file. Moving local files onto the NAS (publishing,
-- docs/architecture.md) will relax this in a later migration.
ALTER TABLE fs_operations ADD CONSTRAINT fs_operations_local_check
  CHECK (operation = 'create_file' OR (dest_root = 'library' AND source_root = 'library'));

DROP INDEX fs_operations_pending_dest;
CREATE UNIQUE INDEX fs_operations_pending_dest ON fs_operations (dest_root, dest_path_key)
  WHERE status = 'pending';

-- A move must name a file of its source root.
CREATE FUNCTION fs_operations_file_root() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.operation = 'move_file' AND NEW.asset_file_id IS NOT NULL AND EXISTS (
       SELECT 1 FROM asset_files WHERE id = NEW.asset_file_id AND root <> NEW.source_root) THEN
    RAISE EXCEPTION 'file % is not in the % root', NEW.asset_file_id, NEW.source_root
      USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER fs_operations_file_root BEFORE INSERT ON fs_operations
  FOR EACH ROW EXECUTE FUNCTION fs_operations_file_root();

-- The watcher sees only the library, so only library paths get suppression tokens; a token for a
-- local path would hide an unrelated library file of the same name.
CREATE OR REPLACE FUNCTION fs_operations_tokens() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO suppression_tokens (fs_operation_id, path_key, expires_at)
    SELECT DISTINCT NEW.id, p.k, now() + interval '10 minutes'
    FROM (VALUES (NEW.source_path_key, NEW.source_root), (NEW.dest_path_key, NEW.dest_root)) AS p (k, r)
    WHERE p.k IS NOT NULL AND p.r = 'library';
  ELSE
    UPDATE suppression_tokens SET expires_at = now() + interval '30 seconds' WHERE fs_operation_id = NEW.id;
  END IF;
  RETURN NULL;
END $$;

-- ---------------------------------------------------------------- folder totals

-- As in 0009, plus the local files: asset_count counts photos with a present file of either root
-- directly in the folder (that is where they are shown). total_file_count and total_bytes count
-- library files only, so they match the NAS; total_local_file_count and total_local_bytes count the
-- local files of the same folders.
DROP FUNCTION folder_children(bigint);
CREATE FUNCTION folder_children(p_parent bigint)
RETURNS TABLE (id bigint, parent_id bigint, name text, relative_path text, folder_count bigint,
               asset_count bigint, total_file_count bigint, total_bytes bigint,
               total_local_file_count bigint, total_local_bytes bigint)
LANGUAGE sql STABLE AS $$
  WITH RECURSIVE tree (top, id) AS (
    SELECT f.id, f.id FROM folders f WHERE f.parent_id = p_parent AND NOT f.in_originals
    UNION ALL
    SELECT t.top, c.id FROM tree t JOIN folders c ON c.parent_id = t.id WHERE NOT c.in_originals
  ), per_folder AS (
    SELECT x.folder_id,
           count(*) FILTER (WHERE x.root = 'library') AS n,
           sum(x.byte_size) FILTER (WHERE x.root = 'library') AS bytes,
           count(*) FILTER (WHERE x.root = 'local') AS local_n,
           sum(x.byte_size) FILTER (WHERE x.root = 'local') AS local_bytes
    FROM asset_files x
    WHERE x.status = 'present' AND x.folder_id IN (SELECT id FROM tree)
    GROUP BY x.folder_id
  ), totals AS (
    SELECT t.top, coalesce(sum(p.n), 0)::bigint AS n, coalesce(sum(p.bytes), 0)::bigint AS bytes,
           coalesce(sum(p.local_n), 0)::bigint AS local_n,
           coalesce(sum(p.local_bytes), 0)::bigint AS local_bytes
    FROM tree t LEFT JOIN per_folder p ON p.folder_id = t.id
    GROUP BY t.top
  )
  SELECT f.id, f.parent_id, f.name, f.relative_path,
         (SELECT count(*) FROM folders c WHERE c.parent_id = f.id AND NOT c.in_originals),
         (SELECT count(DISTINCT x.asset_id) FROM asset_files x
          WHERE x.folder_id = f.id AND x.status = 'present'),
         s.n, s.bytes, s.local_n, s.local_bytes
  FROM totals s JOIN folders f ON f.id = s.top
$$;
