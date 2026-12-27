-- Files outside their source's scope are hidden, never deleted (docs/architecture.md "Sources",
-- Scope). Decided 2026-12-27.
--
-- A source of year folders takes only top-level folders named with a year from first_year on, or
-- with a range of years (`2002-2003`) whose first year is from first_year on. Everything else in it
-- (other top-level folders and all below them, files at its root) is out of scope: the scan does not
-- read it, and files already imported from it are hidden like `[Originals]` copies and files of a
-- removed source. They are never marked missing; their photos keep their tags, faces, people and
-- sets, and come back at once when the scope is widened.
--
-- The rule depends only on a file's folder, so it is stored per folder (`folders.in_scope`) and kept
-- right by the database: a trigger sets it whenever a folder is written (a rename reaches the folders
-- below through the cascaded parent_path), and a change of a source's scope or first_year rewrites
-- the folders whose answer changes, in the same transaction. Nothing is written per file: a file is
-- in scope when its folder is, so moves need nothing either. On 132,000 synthetic files in 3,700
-- folders a scope change took 30 to 150 ms (a flag per file: 2.2 s for 10,800 files, 15 s for
-- 54,000), and counting visible photos took about 150 ms against 143 ms with a flag per file; a page
-- of 200 took 2 ms.
-- The visibility condition for files becomes (docs/architecture.md "Sources", Visibility):
--   NOT f.in_originals AND f.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
--   AND f.folder_id NOT IN (SELECT id FROM folders WHERE NOT in_scope)
-- The last part is a hashed subplan over the partial index folders_out_of_scope (empty while every
-- source takes everything). Use NOT IN: `folder_id IN (... in_scope)` planned a page 15 times slower.

-- ---------------------------------------------------------------- the rule

-- The year a top-level folder name stands for in a source of year folders: `YYYY`, or the first
-- year of `YYYY-YYYY` when the second is not earlier than the first; NULL for any other name.
-- ASCII digits only ([0-9] is a code point range).
CREATE FUNCTION mm_scope_year(p_name text) RETURNS integer
  LANGUAGE sql IMMUTABLE PARALLEL SAFE
  AS $$
    SELECT CASE
      WHEN p_name ~ '^[0-9]{4}$' THEN p_name::integer
      WHEN p_name ~ '^[0-9]{4}-[0-9]{4}$'
           AND substr(p_name, 6, 4)::integer >= substr(p_name, 1, 4)::integer
        THEN substr(p_name, 1, 4)::integer
    END
  $$;

-- Are files in the folder p_folder_path (relative to its source, '' for the source's root) in the
-- scope of a source with this scope and first_year? `everything`: always. `year_folders`: only below
-- a top-level folder whose mm_scope_year is first_year or later; files at the root are not.
CREATE FUNCTION mm_in_scope(p_scope text, p_first_year integer, p_folder_path text) RETURNS boolean
  LANGUAGE sql IMMUTABLE PARALLEL SAFE
  AS $$
    SELECT CASE p_scope
      WHEN 'everything' THEN true
      WHEN 'year_folders' THEN coalesce(mm_scope_year(split_part(p_folder_path, '/', 1)) >= p_first_year, false)
      ELSE false
    END
  $$;

-- ---------------------------------------------------------------- the flag

-- in_scope: files directly in this folder are in the source's scope (mm_in_scope of its path). For
-- every folder but a source's root this is also whether the folder is shown. The root folder of a
-- source of year folders is false (files at the root are out of scope) and is still shown: it is
-- the source itself, at the top of the folder tree. Shown folder (docs/architecture.md "Sources"):
--   NOT d.in_originals AND (d.in_scope OR d.parent_id IS NULL) AND d.source_id IN (sources in use)
-- A constant default writes no row; the rows out of scope now are set below, before the trigger
-- exists (on the family library, scope `everything` since 2026-12-22, that is none).
ALTER TABLE folders ADD COLUMN in_scope boolean NOT NULL DEFAULT true;

UPDATE folders f SET in_scope = false
FROM sources s
WHERE s.id = f.source_id AND NOT mm_in_scope(s.scope, s.first_year, f.relative_path);

CREATE INDEX folders_out_of_scope ON folders (id) WHERE NOT in_scope;

-- Set on every insert, on every change of the path or source (a rename cascades to parent_path of
-- the folders below, which fires this for each of them), and on any direct write of in_scope, which
-- is thus ignored: the flag always follows the source's scope. Named to run after folders_source,
-- which fills source_id on insert; a missing source leaves NULL and fails on NOT NULL.
-- relative_path is generated after BEFORE triggers, so the path is joined here as the column does.
CREATE FUNCTION folders_scope() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.in_scope := (SELECT mm_in_scope(s.scope, s.first_year, mm_join_path(NEW.parent_path, NEW.name))
                   FROM sources s WHERE s.id = NEW.source_id);
  RETURN NEW;
END $$;
CREATE TRIGGER folders_source_scope BEFORE INSERT OR UPDATE OF parent_id, parent_path, name, source_id, in_scope
  ON folders FOR EACH ROW EXECUTE FUNCTION folders_scope();

-- A new scope or first_year: rewrite the folders whose answer changes (the trigger above computes the
-- value; `NOT in_scope` only names the rows). Runs in the transaction of the change, so the photos
-- are hidden or shown at once, exactly as source_scope_preview counted.
CREATE FUNCTION sources_scope() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  UPDATE folders SET in_scope = NOT in_scope
  WHERE source_id = NEW.id AND in_scope <> mm_in_scope(NEW.scope, NEW.first_year, relative_path);
  RETURN NULL;
END $$;
CREATE TRIGGER sources_scope AFTER UPDATE OF scope, first_year ON sources
  FOR EACH ROW WHEN ((OLD.scope, OLD.first_year) IS DISTINCT FROM (NEW.scope, NEW.first_year))
  EXECUTE FUNCTION sources_scope();

-- As in 0016, plus: the scope (scope, first_year) of a source does not change while one of its scans
-- runs or one of its file operations is pending, like its path. A scan decides about missing files
-- by the scope it read with.
CREATE OR REPLACE FUNCTION sources_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.output_dir := coalesce(NEW.output_dir, 'sources/' || NEW.id);
  ELSE
    IF NEW.output_dir <> OLD.output_dir THEN
      RAISE EXCEPTION 'output_dir of a source never changes' USING ERRCODE = 'restrict_violation';
    END IF;
    IF ((OLD.path_key IS NOT NULL AND NEW.path_key IS DISTINCT FROM OLD.path_key)
        OR NEW.removed_at IS DISTINCT FROM OLD.removed_at
        OR (NEW.scope, NEW.first_year) IS DISTINCT FROM (OLD.scope, OLD.first_year)) AND (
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

-- ---------------------------------------------------------------- preview

-- What changing source p_source to (p_scope, p_first_year) would do to the photo lists, before it is
-- saved (previewSourceScope): images and videos shown now that would be hidden, and hidden now that
-- would be shown. "Shown" is the default list condition: a present, visible file (not in
-- [Originals], in a source in use, in a folder in scope). Only photos with a present file in a
-- folder whose flag would change can change; their other files count as they are. A removed source
-- changes nothing (all zero). Computed when asked: the source's folders, then the files of the
-- folders that change.
CREATE FUNCTION source_scope_preview(p_source bigint, p_scope text, p_first_year integer)
RETURNS TABLE (hide_images bigint, hide_videos bigint, show_images bigint, show_videos bigint)
LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF p_scope IS NULL OR p_scope NOT IN ('everything', 'year_folders')
     OR (p_scope = 'year_folders') <> (p_first_year IS NOT NULL)
     OR p_first_year NOT BETWEEN 1800 AND 2999 THEN
    RAISE EXCEPTION 'invalid scope % with first year %', p_scope, p_first_year
      USING ERRCODE = 'invalid_parameter_value';
  END IF;
  RETURN QUERY
  WITH flip AS MATERIALIZED (
    SELECT d.id FROM folders d
    WHERE d.source_id = p_source AND d.in_scope <> mm_in_scope(p_scope, p_first_year, d.relative_path)
  ), changing AS (
    SELECT DISTINCT f.asset_id FROM asset_files f
    WHERE f.folder_id IN (SELECT id FROM flip) AND f.status = 'present' AND NOT f.in_originals
  ), per AS (
    SELECT a.asset_type AS kind,
           bool_or(d.in_scope) AS shown_now,
           bool_or(d.in_scope <> (d.id IN (SELECT id FROM flip))) AS shown_after
    FROM changing c
    JOIN assets a ON a.id = c.asset_id
    JOIN asset_files f ON f.asset_id = c.asset_id AND f.status = 'present' AND NOT f.in_originals
    JOIN folders d ON d.id = f.folder_id
    JOIN sources s ON s.id = f.source_id AND s.removed_at IS NULL
    GROUP BY a.id, a.asset_type
  )
  SELECT count(*) FILTER (WHERE p.shown_now AND NOT p.shown_after AND p.kind = 'image'),
         count(*) FILTER (WHERE p.shown_now AND NOT p.shown_after AND p.kind = 'video'),
         count(*) FILTER (WHERE p.shown_after AND NOT p.shown_now AND p.kind = 'image'),
         count(*) FILTER (WHERE p.shown_after AND NOT p.shown_now AND p.kind = 'video')
  FROM per p;
END $$;

-- ---------------------------------------------------------------- folder totals

-- As in 0016, plus: folders out of scope are left out like hidden ones, with everything below them,
-- and files directly in a source's root count only if the root is in scope.
DROP FUNCTION folder_children(bigint);
CREATE FUNCTION folder_children(p_parent bigint)
RETURNS TABLE (id bigint, parent_id bigint, name text, relative_path text, folder_count bigint,
               asset_count bigint, total_file_count bigint, total_bytes bigint,
               total_local_file_count bigint, total_local_bytes bigint, source_id bigint)
LANGUAGE sql STABLE AS $$
  WITH RECURSIVE tops (id, in_scope) AS (
    SELECT f.id, f.in_scope FROM folders f
    WHERE f.parent_id = p_parent AND NOT f.in_originals AND f.in_scope
    UNION ALL
    SELECT f.id, f.in_scope FROM folders f JOIN sources s ON s.id = f.source_id
    WHERE p_parent IS NULL AND f.parent_id IS NULL AND s.removed_at IS NULL AND s.path IS NOT NULL
  ), tree (top, id, in_scope) AS (
    SELECT t.id, t.id, t.in_scope FROM tops t
    UNION ALL
    SELECT t.top, c.id, c.in_scope FROM tree t JOIN folders c ON c.parent_id = t.id
    WHERE NOT c.in_originals AND c.in_scope
  ), per_folder AS (
    SELECT x.folder_id,
           count(*) FILTER (WHERE x.root = 'library') AS n,
           sum(x.byte_size) FILTER (WHERE x.root = 'library') AS bytes,
           count(*) FILTER (WHERE x.root = 'local') AS local_n,
           sum(x.byte_size) FILTER (WHERE x.root = 'local') AS local_bytes
    FROM asset_files x
    WHERE x.status = 'present' AND x.folder_id IN (SELECT t.id FROM tree t WHERE t.in_scope)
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
         (SELECT count(*) FROM folders c WHERE c.parent_id = f.id AND NOT c.in_originals AND c.in_scope),
         (SELECT count(DISTINCT x.asset_id) FROM asset_files x
          WHERE f.in_scope AND x.folder_id = f.id AND x.status = 'present'),
         s.n, s.bytes, s.local_n, s.local_bytes, f.source_id
  FROM totals s JOIN folders f ON f.id = s.top JOIN sources src ON src.id = f.source_id
$$;

-- Not changed: video_nearby_photos and videos_near_photo (0020). A video and its nearby photos share
-- a folder, so they are in scope together; the guesses of a video hidden by scope stay up to date
-- and are right at once when the scope is widened. The API shows them only for visible videos.
