-- After 0021: folders outside their source's scope are flagged, so their files are hidden; nothing
-- else changed; the flag follows later scope changes; folder totals leave them out.
\ir ../helpers.sql
CREATE FUNCTION pg_temp.shown(p_file bigint) RETURNS boolean LANGUAGE sql AS $$
  SELECT NOT f.in_originals AND f.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
         AND f.folder_id NOT IN (SELECT id FROM folders WHERE NOT in_scope)
  FROM asset_files f WHERE f.id = p_file
$$;
BEGIN;
DO $$
DECLARE lib bigint; s2 bigint; r record; p record;
BEGIN
  SELECT id INTO lib FROM sources WHERE output_dir = '';
  SELECT id INTO s2 FROM sources WHERE name = 'Upgrade scans';

  PERFORM pg_temp.ok((SELECT array_agg(relative_path ORDER BY relative_path) FROM asset_files
                      WHERE source_id = lib AND pg_temp.shown(id)) = ARRAY['2002-2003/b.jpg', '2015/a.jpg'],
    'files in year and range folders are shown');
  PERFORM pg_temp.ok((SELECT array_agg(relative_path ORDER BY relative_path) FROM asset_files
                      WHERE source_id = lib AND NOT pg_temp.shown(id)) = ARRAY['c.jpg', 'Family/c.jpg'],
    'files in a non-year folder and at the root are hidden');
  PERFORM pg_temp.ok((SELECT bool_and(pg_temp.shown(id)) FROM asset_files WHERE source_id = s2), 'a source of everything is untouched');
  PERFORM pg_temp.ok((SELECT array_agg(relative_path ORDER BY relative_path) FROM folders WHERE NOT in_scope) = ARRAY['', 'Family'],
    'out of scope: the non-year folder and the root of the library (for its files)');
  PERFORM pg_temp.ok((SELECT count(*) FROM asset_files WHERE status = 'present') = 5 AND (SELECT max(revision) FROM asset_files) = 1,
    'nothing marked missing, no file written');

  SELECT * INTO r FROM folder_children(NULL) WHERE source_id = lib;
  PERFORM pg_temp.ok(r.folder_count = 2 AND r.asset_count = 0 AND r.total_file_count = 2,
    format('the library is listed, with totals without Family and the root file (got %s)', r));
  SELECT * INTO p FROM source_scope_preview(lib, 'everything', NULL);
  PERFORM pg_temp.ok(p.show_images = 1 AND p.hide_images = 0, format('widening would show c (got %s)', p));

  UPDATE sources SET scope = 'everything', first_year = NULL WHERE id = lib;
  PERFORM pg_temp.ok(NOT EXISTS (SELECT 1 FROM folders WHERE NOT in_scope)
    AND (SELECT bool_and(pg_temp.shown(id)) FROM asset_files), 'widening shows every file');
  PERFORM pg_temp.ok((SELECT folder_count FROM folder_children(NULL) WHERE source_id = lib) = 3, 'and lists Family');
END $$;
ROLLBACK;
