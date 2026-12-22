-- Source folders (docs/architecture.md "Sources"). The admin adds and removes folders the server can
-- read: a local disk, a mapped drive or a network share. Every source is read-only, like the
-- library before it. The library (MM_LIBRARY_ROOT) becomes the first source and keeps its year
-- rule. Everything the app creates for a source stays under the output root, in a tree of its own
-- (output_dir).
--
-- A source has its own folder tree: one root folder, and relative paths of the same form as
-- before, so existing paths, path keys and searches do not change. A file, folder, scan and file
-- operation belongs to exactly one source and never changes it, so moves and renames stay inside
-- one source.
--
-- Removing a source hides its files (they count as hidden, like `[Originals]` files) and keeps
-- every row; adding the same folder again clears removed_at on the same row, and the photos come
-- back with their tags, faces, people, ratings and sets.

-- ---------------------------------------------------------------- sources

CREATE TABLE sources (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name         text NOT NULL CHECK (name = btrim(name) AND name <> '' AND char_length(name) <= 100),
  -- The folder as the server opens it (`D:\Photos`, `\\nas\family\Pics`, `/share/Pics`), and the key
  -- the server compares it by (docs/architecture.md "Comparing source paths"): '/' separators, no
  -- trailing separator, `d:` for a drive root, `//host/share` for a share; on Windows also NFC and
  -- lower case. Both NULL only for the first source, until the server fills them from
  -- MM_LIBRARY_ROOT at its first start.
  path         text CHECK (path <> ''),
  path_key     text COLLATE "C" UNIQUE
               CHECK (path_key ~ '^(//[^/]+/[^/]+|[a-z]:)?(/[^/]+)*$' AND path_key <> ''),
  -- everything: every folder and file below the path. year_folders: only top-level folders named
  -- with a four-digit year from first_year on, with no upper limit (the library's rule).
  scope        text NOT NULL DEFAULT 'everything' CHECK (scope IN ('everything', 'year_folders')),
  first_year   smallint CHECK (first_year BETWEEN 1800 AND 2999),
  -- Where the app's own files for this source go, relative to MM_OUTPUT_ROOT: '' for the first
  -- source (files/ and sidecars/ as before), 'sources/<id>' for every later one. Set on insert.
  output_dir   text NOT NULL UNIQUE,
  created_by   bigint REFERENCES users,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  revision     integer NOT NULL DEFAULT 1,
  removed_at   timestamptz,                    -- NULL while the source is in use
  removed_by   bigint REFERENCES users,
  CONSTRAINT sources_scope_year_check CHECK ((scope = 'year_folders') = (first_year IS NOT NULL)),
  CONSTRAINT sources_path_pair_check CHECK ((path IS NULL) = (path_key IS NULL)),
  CONSTRAINT sources_unset_path_check CHECK (path IS NOT NULL OR output_dir = ''),
  CONSTRAINT sources_output_dir_check CHECK (output_dir IN ('', 'sources/' || id))
);
-- Names are shown as the top level of the folder tree.
CREATE UNIQUE INDEX sources_active_name ON sources (mm_path_key(name)) WHERE removed_at IS NULL;

CREATE TRIGGER sources_revision BEFORE UPDATE ON sources FOR EACH ROW EXECUTE FUNCTION bump_revision();

-- Fills output_dir; keeps it fixed; refuses overlapping sources; and refuses to move or remove a
-- source while one of its scans runs or one of its file operations is pending. Filling the unset
-- path of the first source is not a move: the server does it at start, before recovery, when a
-- scan row may still say running after a crash.
CREATE FUNCTION sources_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.output_dir := coalesce(NEW.output_dir, 'sources/' || NEW.id);
  ELSE
    IF NEW.output_dir <> OLD.output_dir THEN
      RAISE EXCEPTION 'output_dir of a source never changes' USING ERRCODE = 'restrict_violation';
    END IF;
    IF ((OLD.path_key IS NOT NULL AND NEW.path_key IS DISTINCT FROM OLD.path_key)
        OR NEW.removed_at IS DISTINCT FROM OLD.removed_at) AND (
         EXISTS (SELECT 1 FROM scan_runs WHERE source_id = NEW.id AND status = 'running')
         OR EXISTS (SELECT 1 FROM fs_operations WHERE source_id = NEW.id AND status = 'pending')) THEN
      RAISE EXCEPTION 'source % is being scanned or has pending file operations', NEW.id
        USING ERRCODE = 'object_in_use';
    END IF;
  END IF;
  IF NEW.removed_at IS NULL AND NEW.path_key <> '' THEN
    -- One adder at a time, so two requests cannot add nested folders together.
    PERFORM pg_advisory_xact_lock(hashtextextended('mm_sources', 0));
    IF EXISTS (SELECT 1 FROM sources s
               WHERE s.id <> NEW.id AND s.removed_at IS NULL AND s.path_key IS NOT NULL
                 AND (s.path_key = NEW.path_key
                      OR starts_with(NEW.path_key, s.path_key || '/')
                      OR starts_with(s.path_key, NEW.path_key || '/'))) THEN
      RAISE EXCEPTION 'source folder % overlaps another source', NEW.path
        USING ERRCODE = 'exclusion_violation';
    END IF;
  END IF;
  RETURN NEW;
END $$;

-- The library becomes the first source. Its path comes from MM_LIBRARY_ROOT at the next start.
INSERT INTO sources (name, scope, first_year, output_dir)
VALUES ('Photo library', 'year_folders', 1997, '');

-- Compatibility for scans and file operations that do not name a source: while only one source
-- exists (removed or not), it is that one. Sources are never deleted, so once a second one exists
-- this returns NULL for ever, and a caller that names no source fails on NOT NULL. Code must always
-- name the source; this only keeps single-source callers working while they are changed.
CREATE FUNCTION mm_only_source() RETURNS bigint LANGUAGE sql STABLE
  AS $$ SELECT CASE WHEN count(*) = 1 THEN min(id) END FROM sources $$;

-- ---------------------------------------------------------------- folders

-- Existing rows belong to the first source. New columns get it as a constant default, which writes
-- no row; the defaults are dropped again at once, so new rows must say their source (or take it
-- from a parent, file or operation, by the triggers below).
DO $$
DECLARE v bigint := (SELECT id FROM sources WHERE output_dir = '');
BEGIN
  EXECUTE format('ALTER TABLE folders ADD COLUMN source_id bigint NOT NULL DEFAULT %s REFERENCES sources', v);
  EXECUTE format('ALTER TABLE asset_files ADD COLUMN source_id bigint NOT NULL DEFAULT %s REFERENCES sources', v);
  EXECUTE format('ALTER TABLE scan_runs ADD COLUMN source_id bigint NOT NULL DEFAULT %s REFERENCES sources', v);
  EXECUTE format('ALTER TABLE fs_operations ADD COLUMN source_id bigint NOT NULL DEFAULT %s REFERENCES sources', v);
  EXECUTE format('ALTER TABLE suppression_tokens ADD COLUMN source_id bigint NOT NULL DEFAULT %s REFERENCES sources', v);
END $$;
ALTER TABLE folders ALTER COLUMN source_id DROP DEFAULT;
ALTER TABLE asset_files ALTER COLUMN source_id DROP DEFAULT;
ALTER TABLE scan_runs ALTER COLUMN source_id DROP DEFAULT;
ALTER TABLE fs_operations ALTER COLUMN source_id DROP DEFAULT;
ALTER TABLE suppression_tokens ALTER COLUMN source_id DROP DEFAULT;

-- One root folder per source (name ''); paths are unique within a source; a subfolder is in the
-- source of its parent.
ALTER TABLE folders DROP CONSTRAINT folders_path_key_key;
ALTER TABLE folders ADD CONSTRAINT folders_source_path_key UNIQUE (source_id, path_key);
ALTER TABLE folders ADD CONSTRAINT folders_id_source_key UNIQUE (id, source_id);
ALTER TABLE folders ADD CONSTRAINT folders_parent_source_fkey
  FOREIGN KEY (parent_id, source_id) REFERENCES folders (id, source_id);
CREATE UNIQUE INDEX folders_one_root ON folders (source_id) WHERE parent_id IS NULL;

-- A new subfolder takes its parent's source; the source of a folder never changes. A root folder
-- is made by sources_root_folder (mm_only_source covers single-source callers).
CREATE FUNCTION folders_source() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.source_id IS NULL AND NEW.parent_id IS NOT NULL THEN
      SELECT source_id INTO NEW.source_id FROM folders WHERE id = NEW.parent_id;
    END IF;
    NEW.source_id := coalesce(NEW.source_id, mm_only_source());
  ELSIF NEW.source_id <> OLD.source_id THEN
    RAISE EXCEPTION 'a folder never changes its source' USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER folders_source BEFORE INSERT OR UPDATE OF source_id ON folders
  FOR EACH ROW EXECUTE FUNCTION folders_source();

-- Every later source gets its root folder with it.
CREATE FUNCTION sources_root_folder() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO folders (source_id, name) VALUES (NEW.id, '');
  RETURN NULL;
END $$;
CREATE TRIGGER sources_root_folder AFTER INSERT ON sources
  FOR EACH ROW EXECUTE FUNCTION sources_root_folder();
CREATE TRIGGER sources_guard BEFORE INSERT OR UPDATE ON sources
  FOR EACH ROW EXECUTE FUNCTION sources_guard();

-- ---------------------------------------------------------------- asset_files

ALTER TABLE asset_files DROP CONSTRAINT asset_files_root_path_key;
ALTER TABLE asset_files ADD CONSTRAINT asset_files_source_root_path_key UNIQUE (source_id, root, path_key);
ALTER TABLE asset_files ADD CONSTRAINT asset_files_folder_source_fkey
  FOREIGN KEY (folder_id, source_id) REFERENCES folders (id, source_id);

-- A new file takes the source of its folder; the source never changes, so a move to a folder of
-- another source fails on the foreign key.
--
-- Files of a removed source are hidden like `[Originals]` files, by the condition the API adds next
-- to `NOT in_originals` wherever it applies the visibility rules (docs/architecture.md "Sources"):
--   NOT f.in_originals AND f.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
-- Nothing is written per file, so removing or restoring a source of 110,000 files changes one row
-- and takes effect at once (a stored flag cost 10 to 16 s of index writes on the dev PC).
CREATE FUNCTION asset_files_source() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.source_id IS NULL THEN
      SELECT source_id INTO NEW.source_id FROM folders WHERE id = NEW.folder_id;
    END IF;
  ELSIF NEW.source_id <> OLD.source_id THEN
    RAISE EXCEPTION 'a file never changes its source' USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER asset_files_source BEFORE INSERT OR UPDATE OF source_id ON asset_files
  FOR EACH ROW EXECUTE FUNCTION asset_files_source();

-- ---------------------------------------------------------------- scan_runs

-- Every scan reads one source (folder_id NULL: the whole source). A folder scan names a folder of
-- that source.
ALTER TABLE scan_runs DROP CONSTRAINT scan_runs_folder_id_fkey;
ALTER TABLE scan_runs ADD CONSTRAINT scan_runs_folder_source_fkey
  FOREIGN KEY (folder_id, source_id) REFERENCES folders (id, source_id) ON DELETE SET NULL (folder_id);
CREATE INDEX scan_runs_source ON scan_runs (source_id, id);

CREATE FUNCTION scan_runs_source() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.source_id IS NULL AND NEW.folder_id IS NOT NULL THEN
    SELECT source_id INTO NEW.source_id FROM folders WHERE id = NEW.folder_id;
  END IF;
  NEW.source_id := coalesce(NEW.source_id, mm_only_source());
  IF TG_OP = 'UPDATE' AND NEW.source_id <> OLD.source_id THEN
    RAISE EXCEPTION 'a scan never changes its source' USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER scan_runs_source BEFORE INSERT OR UPDATE OF source_id ON scan_runs
  FOR EACH ROW EXECUTE FUNCTION scan_runs_source();

-- ---------------------------------------------------------------- fs_operations

-- An operation works inside one source: source_path and dest_path are both in it (in the roots
-- source_root and dest_root). The source comes from the operation it undoes, or from its file;
-- folder operations and created files must name it (mm_only_source covers single-source callers).
DROP INDEX fs_operations_pending_dest;
CREATE UNIQUE INDEX fs_operations_pending_dest ON fs_operations (source_id, dest_root, dest_path_key)
  WHERE status = 'pending';

CREATE OR REPLACE FUNCTION fs_operations_file_root() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_source bigint; v_root text;
BEGIN
  IF NEW.undoes_id IS NOT NULL THEN
    SELECT source_id INTO v_source FROM fs_operations WHERE id = NEW.undoes_id;
    NEW.source_id := coalesce(NEW.source_id, v_source);
    IF NEW.source_id <> v_source THEN
      RAISE EXCEPTION 'an undo stays in the source of the operation it undoes'
        USING ERRCODE = 'check_violation';
    END IF;
  END IF;
  IF NEW.asset_file_id IS NOT NULL THEN
    SELECT source_id, root INTO v_source, v_root FROM asset_files WHERE id = NEW.asset_file_id;
    IF FOUND THEN
      NEW.source_id := coalesce(NEW.source_id, v_source);
      IF NEW.source_id <> v_source THEN
        RAISE EXCEPTION 'file % is in source %, not %', NEW.asset_file_id, v_source, NEW.source_id
          USING ERRCODE = 'check_violation';
      END IF;
      IF NEW.operation = 'move_file' AND v_root <> NEW.source_root THEN
        RAISE EXCEPTION 'file % is not in the % root', NEW.asset_file_id, NEW.source_root
          USING ERRCODE = 'check_violation';
      END IF;
    END IF;
  END IF;
  NEW.source_id := coalesce(NEW.source_id, mm_only_source());
  RETURN NEW;
END $$;

-- Tokens name the source too: the watcher of one source must not skip a path of another.
CREATE OR REPLACE FUNCTION fs_operations_tokens() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO suppression_tokens (fs_operation_id, path_key, expires_at, source_id)
    SELECT DISTINCT NEW.id, p.k, now() + interval '10 minutes', NEW.source_id
    FROM (VALUES (NEW.source_path_key, NEW.source_root), (NEW.dest_path_key, NEW.dest_root)) AS p (k, r)
    WHERE p.k IS NOT NULL AND p.r = 'library';
  ELSE
    UPDATE suppression_tokens SET expires_at = now() + interval '30 seconds' WHERE fs_operation_id = NEW.id;
  END IF;
  RETURN NULL;
END $$;

-- ---------------------------------------------------------------- folder totals

-- As in 0011, plus: p_parent NULL lists the root folder of every source in use (not removed, path
-- set), named with the source's name, with the totals of the whole source. source_id is added as
-- the last column.
DROP FUNCTION folder_children(bigint);
CREATE FUNCTION folder_children(p_parent bigint)
RETURNS TABLE (id bigint, parent_id bigint, name text, relative_path text, folder_count bigint,
               asset_count bigint, total_file_count bigint, total_bytes bigint,
               total_local_file_count bigint, total_local_bytes bigint, source_id bigint)
LANGUAGE sql STABLE AS $$
  WITH RECURSIVE tops (id) AS (
    SELECT f.id FROM folders f WHERE f.parent_id = p_parent AND NOT f.in_originals
    UNION ALL
    SELECT f.id FROM folders f JOIN sources s ON s.id = f.source_id
    WHERE p_parent IS NULL AND f.parent_id IS NULL AND s.removed_at IS NULL AND s.path IS NOT NULL
  ), tree (top, id) AS (
    SELECT t.id, t.id FROM tops t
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
  SELECT f.id, f.parent_id, CASE WHEN f.parent_id IS NULL THEN src.name ELSE f.name END,
         f.relative_path,
         (SELECT count(*) FROM folders c WHERE c.parent_id = f.id AND NOT c.in_originals),
         (SELECT count(DISTINCT x.asset_id) FROM asset_files x
          WHERE x.folder_id = f.id AND x.status = 'present'),
         s.n, s.bytes, s.local_n, s.local_bytes, f.source_id
  FROM totals s JOIN folders f ON f.id = s.top JOIN sources src ON src.id = f.source_id
$$;
