-- Hidden originals and folder totals.
--
-- `[Originals]` folders hold untouched originals of edited photos. They are imported and linked
-- (derived_from_id), but never shown to users: a file in such a folder, or anywhere below one, is
-- hidden, and so is a photo that has no other file. The API leaves both out by default
-- (`versions=latest`, docs/openapi.yaml "Hidden originals").

-- True if any component of a relative path is `[Originals]`, in any case.
CREATE FUNCTION mm_in_originals(p_path text) RETURNS boolean
  LANGUAGE sql IMMUTABLE PARALLEL SAFE
  AS $$ SELECT coalesce(pg_catalog.lower(p_path) ~ '(^|/)\[originals\](/|$)', false) $$;

-- Generated from the paths, so renames (which cascade to the path columns) keep them right.
ALTER TABLE folders ADD COLUMN in_originals boolean NOT NULL
  GENERATED ALWAYS AS (mm_in_originals(mm_join_path(parent_path, name))) STORED;
ALTER TABLE asset_files ADD COLUMN in_originals boolean NOT NULL
  GENERATED ALWAYS AS (mm_in_originals(folder_path)) STORED;

-- Folder totals are computed per request (about 110,000 files): an index-only scan of this index
-- instead of reading the table.
CREATE INDEX asset_files_folder_present ON asset_files (folder_id) INCLUDE (byte_size)
  WHERE status = 'present';

-- The visible subfolders of one folder, with the counts of `Folder` in docs/openapi.yaml:
--   folder_count      visible direct subfolders
--   asset_count       photos with a present file directly in the folder (one per photo)
--   total_file_count  present files in the folder and all visible folders below it; a photo with
--                     two copies counts twice, as two files
--   total_bytes       the sum of their sizes (asset_files.byte_size)
-- Hidden folders, and everything below them, are left out and not counted. Missing files are not
-- counted. Rows come in no particular order.
CREATE FUNCTION folder_children(p_parent bigint)
RETURNS TABLE (id bigint, parent_id bigint, name text, relative_path text, folder_count bigint,
               asset_count bigint, total_file_count bigint, total_bytes bigint)
LANGUAGE sql STABLE AS $$
  WITH RECURSIVE tree (top, id) AS (
    SELECT f.id, f.id FROM folders f WHERE f.parent_id = p_parent AND NOT f.in_originals
    UNION ALL
    SELECT t.top, c.id FROM tree t JOIN folders c ON c.parent_id = t.id WHERE NOT c.in_originals
  ), per_folder AS (
    SELECT x.folder_id, count(*) AS n, sum(x.byte_size) AS bytes FROM asset_files x
    WHERE x.status = 'present' AND x.folder_id IN (SELECT id FROM tree)
    GROUP BY x.folder_id
  ), totals AS (
    SELECT t.top, coalesce(sum(p.n), 0)::bigint AS n, coalesce(sum(p.bytes), 0)::bigint AS bytes
    FROM tree t LEFT JOIN per_folder p ON p.folder_id = t.id
    GROUP BY t.top
  )
  SELECT f.id, f.parent_id, f.name, f.relative_path,
         (SELECT count(*) FROM folders c WHERE c.parent_id = f.id AND NOT c.in_originals),
         (SELECT count(DISTINCT x.asset_id) FROM asset_files x
          WHERE x.folder_id = f.id AND x.status = 'present'),
         s.n, s.bytes
  FROM totals s JOIN folders f ON f.id = s.top
$$;
