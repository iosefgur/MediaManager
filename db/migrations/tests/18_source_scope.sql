\ir helpers.sql
-- The visibility condition the API uses for files since 0021 (docs/architecture.md "Sources").
CREATE FUNCTION pg_temp.shown(p_file bigint) RETURNS boolean LANGUAGE sql AS $$
  SELECT NOT f.in_originals AND f.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)
         AND f.folder_id NOT IN (SELECT id FROM folders WHERE NOT in_scope)
  FROM asset_files f WHERE f.id = p_file
$$;
CREATE FUNCTION pg_temp.video(p_seed text) RETURNS bigint LANGUAGE sql AS $$
  INSERT INTO assets (asset_type, content_hash, byte_size, mime_type)
  VALUES ('video', sha256(p_seed::bytea), 5000000, 'video/mp4') RETURNING id
$$;
BEGIN;
DO $$
DECLARE u bigint; lib bigint; s2 bigint; root1 bigint; root2 bigint;
        y15 bigint; y15m bigint; rng bigint; bad bigint; old bigint; oldr bigint; fam bigint; famsub bigint; mnt bigint;
        orig bigint; misc bigint;
        a bigint; b bigint; c bigint; d bigint; v bigint; w bigint; e bigint; g bigint;
        fa bigint; fb bigint; fb2 bigint; fc bigint; fd bigint; fv bigint; fw bigint; fe bigint; fg bigint;
        froot bigint; floc bigint; forig bigint; fmisc bigint; run bigint; rev integer; r record; p record;
BEGIN
  -- The rule on names: a year, or a range whose second year is not earlier; ASCII digits only.
  PERFORM pg_temp.ok(mm_scope_year('2015') = 2015 AND mm_scope_year('0999') = 999, 'a four-digit year');
  PERFORM pg_temp.ok(mm_scope_year('2002-2003') = 2002 AND mm_scope_year('2002-2002') = 2002
    AND mm_scope_year('1999-2010') = 1999, 'a range stands for its first year');
  PERFORM pg_temp.ok(mm_scope_year('2003-2002') IS NULL, 'a range backwards is not a year folder');
  PERFORM pg_temp.ok(mm_scope_year('Family') IS NULL AND mm_scope_year('') IS NULL AND mm_scope_year(NULL) IS NULL
    AND mm_scope_year('201') IS NULL AND mm_scope_year('20150') IS NULL AND mm_scope_year('2002 - 2003') IS NULL
    AND mm_scope_year('2002-03') IS NULL AND mm_scope_year('2002-2003-2004') IS NULL AND mm_scope_year('2015 trip') IS NULL
    AND mm_scope_year(' 2015') IS NULL AND mm_scope_year('2002_2003') IS NULL, 'other names are not');
  PERFORM pg_temp.ok(mm_scope_year(U&'\FF12\FF10\FF11\FF15') IS NULL AND mm_scope_year(U&'\0662\0660\0661\0665') IS NULL,
    'digits other than ASCII are not');
  PERFORM pg_temp.ok(mm_in_scope('everything', NULL, '') AND mm_in_scope('everything', NULL, 'Family/x'), 'everything takes all');
  PERFORM pg_temp.ok(mm_in_scope('year_folders', 1997, '2015') AND mm_in_scope('year_folders', 1997, '2015/07/[Originals]')
    AND mm_in_scope('year_folders', 1997, '1997') AND mm_in_scope('year_folders', 1997, '2002-2003/Trip'),
    'year folders and ranges from the first year, and everything below them');
  PERFORM pg_temp.ok(NOT mm_in_scope('year_folders', 1997, '1996') AND NOT mm_in_scope('year_folders', 1997, '1996-1998')
    AND NOT mm_in_scope('year_folders', 1997, '') AND NOT mm_in_scope('year_folders', 1997, 'Family/2015')
    AND NOT mm_in_scope('year_folders', 1997, 'mnt'), 'earlier years, ranges that start earlier, the root and other names are out');
  PERFORM pg_temp.ok(NOT mm_in_scope('other', NULL, '2015'), 'an unknown scope takes nothing');

  -- The library: year folders from 1997. Folders and files get their flag when written.
  u := pg_temp.new_user('scope_admin', 'admin');
  SELECT id INTO lib FROM sources;
  UPDATE sources SET path = '\\nas\family\Pics', path_key = '//nas/family/pics' WHERE id = lib;
  root1 := (SELECT id FROM folders WHERE parent_id IS NULL AND source_id = lib);
  y15 := pg_temp.new_folder('', '2015');
  y15m := pg_temp.new_folder('2015', '07');
  orig := pg_temp.new_folder('2015/07', '[Originals]');
  rng := pg_temp.new_folder('', '2002-2003');
  bad := pg_temp.new_folder('', '2003-2002');
  old := pg_temp.new_folder('', '1996');
  oldr := pg_temp.new_folder('', '1996-1998');
  fam := pg_temp.new_folder('', 'Family');
  famsub := pg_temp.new_folder('family', '2015');
  mnt := pg_temp.new_folder('', 'mnt');
  PERFORM pg_temp.ok((SELECT bool_and(in_scope) FROM folders WHERE id IN (y15, y15m, orig, rng)),
    'year and range folders and what is below them are in scope');
  PERFORM pg_temp.ok(NOT (SELECT in_scope FROM folders WHERE id = root1), 'files at the root of year folders are not');
  PERFORM pg_temp.ok(NOT (SELECT bool_or(in_scope) FROM folders WHERE id IN (bad, old, oldr, fam, famsub, mnt)),
    'other top-level folders and everything below them are out');

  a := pg_temp.new_asset('scope a');     -- only in 2015
  b := pg_temp.new_asset('scope b');     -- in Family and in 2002-2003
  c := pg_temp.new_asset('scope c');     -- only in Family (below it, in a year-named folder)
  d := pg_temp.new_asset('scope d');     -- only in mnt, its file missing
  e := pg_temp.new_asset('scope e');     -- only at the root of the source
  g := pg_temp.new_asset('scope g');     -- only in 1996-1998
  v := pg_temp.video('scope v');         -- a video only in Family
  w := pg_temp.video('scope w');         -- a video in 2015
  fa := pg_temp.new_file(a, y15m, 'a.jpg');
  forig := pg_temp.new_file(a, orig, 'a.jpg');
  fb := pg_temp.new_file(b, fam, 'b.jpg');
  fb2 := pg_temp.new_file(b, rng, 'b.jpg');
  fc := pg_temp.new_file(c, famsub, 'c.jpg');
  fd := pg_temp.new_file(d, mnt, 'd.jpg');
  UPDATE asset_files SET status = 'missing', missing_since = now() WHERE id = fd;
  fe := pg_temp.new_file(e, root1, 'e.jpg');
  fg := pg_temp.new_file(g, oldr, 'g.jpg');
  fv := pg_temp.new_file(v, fam, 'v.mp4');
  fw := pg_temp.new_file(w, y15, 'w.mp4');
  INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, root)
  VALUES (c, fam, 'Family', 'c_edit.jpg', 300, 1, 'local') RETURNING id INTO floc;

  PERFORM pg_temp.ok(pg_temp.shown(fa) AND pg_temp.shown(fb2) AND pg_temp.shown(fw), 'files in year and range folders are shown');
  PERFORM pg_temp.ok(NOT pg_temp.shown(forig), 'an [Originals] copy stays hidden');
  PERFORM pg_temp.ok(NOT (pg_temp.shown(fb) OR pg_temp.shown(fc) OR pg_temp.shown(fd) OR pg_temp.shown(fe)
                          OR pg_temp.shown(fg) OR pg_temp.shown(fv) OR pg_temp.shown(floc)),
    'files outside the scope are hidden: other folders, the root, an early range, local files mirroring them');
  PERFORM pg_temp.ok((SELECT status FROM asset_files WHERE id = fb) = 'present', 'hidden, not missing');

  -- The flag cannot be written by hand: it always follows the source's scope.
  UPDATE folders SET in_scope = true WHERE id = fam;
  PERFORM pg_temp.ok(NOT (SELECT in_scope FROM folders WHERE id = fam) AND NOT pg_temp.shown(fb), 'a direct write is ignored');
  UPDATE folders SET in_scope = false WHERE id = y15m;
  PERFORM pg_temp.ok((SELECT in_scope FROM folders WHERE id = y15m) AND pg_temp.shown(fa), 'either way');

  -- Renames and moves: the flag follows the path, down the tree.
  UPDATE folders SET name = '2010' WHERE id = fam;
  PERFORM pg_temp.ok(pg_temp.shown(fb) AND pg_temp.shown(fc) AND pg_temp.shown(fv) AND pg_temp.shown(floc)
    AND (SELECT in_scope FROM folders WHERE id = famsub), 'renaming a folder to a year shows it and everything below');
  UPDATE folders SET name = 'Family' WHERE id = fam;
  PERFORM pg_temp.ok(NOT pg_temp.shown(fb) AND NOT pg_temp.shown(fc) AND NOT (SELECT in_scope FROM folders WHERE id = famsub),
    'and back');
  UPDATE asset_files SET folder_id = y15, folder_path = '2015' WHERE id = fe;
  PERFORM pg_temp.ok(pg_temp.shown(fe), 'a file moved into a year folder is shown');
  UPDATE asset_files SET folder_id = root1, folder_path = '' WHERE id = fe;
  PERFORM pg_temp.ok(NOT pg_temp.shown(fe), 'and hidden again at the root');

  -- Folder tree: out-of-scope folders are not listed or counted, nor files at the root.
  PERFORM pg_temp.ok((SELECT array_agg(name ORDER BY name) FROM folder_children(root1)) = ARRAY['2002-2003', '2015'],
    'only the year and range folders are listed');
  SELECT * INTO r FROM folder_children(NULL) WHERE source_id = lib;
  PERFORM pg_temp.ok(r.folder_count = 2 AND r.asset_count = 0 AND r.total_file_count = 3 AND r.total_local_file_count = 0,
    format('the source''s totals leave out what is out of scope (got %s, %s, %s, %s)',
           r.folder_count, r.asset_count, r.total_file_count, r.total_local_file_count));

  -- A second source takes everything; the first one's scope does not touch it.
  INSERT INTO sources (name, path, path_key, created_by) VALUES ('Scans', 'D:\Scans', 'd:/scans', u) RETURNING id INTO s2;
  root2 := (SELECT id FROM folders WHERE parent_id IS NULL AND source_id = s2);
  INSERT INTO folders (parent_id, parent_path, name) VALUES (root2, '', 'Misc') RETURNING id INTO misc;
  fmisc := pg_temp.new_file(c, misc, 'c.jpg');
  PERFORM pg_temp.ok(pg_temp.shown(fmisc) AND (SELECT in_scope FROM folders WHERE id = misc), 'everything is in scope there');

  -- Preview: what a new scope would hide and show, counted per photo, before it is saved.
  -- Widening to everything shows e, g and the video v. b is shown already (2002-2003), c is shown
  -- through the second source, and d's only file is missing.
  SELECT * INTO p FROM source_scope_preview(lib, 'everything', NULL);
  PERFORM pg_temp.ok(p.hide_images = 0 AND p.hide_videos = 0 AND p.show_images = 2 AND p.show_videos = 1,
    format('widening shows e and g and the video (got %s)', p));
  SELECT * INTO p FROM source_scope_preview(lib, 'year_folders', 1997);
  PERFORM pg_temp.ok(p = ROW(0::bigint, 0::bigint, 0::bigint, 0::bigint), 'the same scope changes nothing');
  SELECT * INTO p FROM source_scope_preview(lib, 'year_folders', 2003);
  PERFORM pg_temp.ok(p.hide_images = 1 AND p.hide_videos = 0 AND p.show_images = 0 AND p.show_videos = 0,
    format('a later first year hides b, whose shown copy is in 2002-2003; 2015 stays (got %s)', p));
  SELECT * INTO p FROM source_scope_preview(lib, 'year_folders', 1990);
  PERFORM pg_temp.ok(p.show_images = 1 AND p.hide_images = 0, format('an earlier first year shows the 1996 range (got %s)', p));
  SELECT * INTO p FROM source_scope_preview(s2, 'year_folders', 1997);
  PERFORM pg_temp.ok(p.hide_images = 1 AND p.show_images = 0,
    format('narrowing the second source hides c, whose other copies are out of scope too (got %s)', p));
  PERFORM pg_temp.fails(format($q$SELECT source_scope_preview(%s, 'year_folders', NULL)$q$, lib), '22023', 'year folders need a first year');
  PERFORM pg_temp.fails(format($q$SELECT source_scope_preview(%s, 'everything', 2000)$q$, lib), '22023', 'everything has none');
  PERFORM pg_temp.fails(format($q$SELECT source_scope_preview(%s, 'all', NULL)$q$, lib), '22023', 'unknown scope');
  PERFORM pg_temp.fails(format($q$SELECT source_scope_preview(%s, 'year_folders', 3000)$q$, lib), '22023', 'year out of range');

  -- Saving the scope applies at once, rewrites only the rows that change, and keeps file revisions.
  rev := (SELECT revision FROM asset_files WHERE id = fb);
  UPDATE sources SET scope = 'everything', first_year = NULL WHERE id = lib;
  PERFORM pg_temp.ok(pg_temp.shown(fb) AND pg_temp.shown(fc) AND pg_temp.shown(fe) AND pg_temp.shown(fg) AND pg_temp.shown(fv)
    AND pg_temp.shown(floc), 'everything: every file is shown at once');
  PERFORM pg_temp.ok(NOT pg_temp.shown(forig), 'except [Originals]');
  PERFORM pg_temp.ok((SELECT bool_and(in_scope) FROM folders WHERE source_id = lib), 'and every folder');
  PERFORM pg_temp.ok((SELECT revision FROM asset_files WHERE id = fb) = rev, 'a scope change is not a change of the file');
  PERFORM pg_temp.ok((SELECT count(*) FROM folder_children(root1)) = 7, 'every top-level folder is listed');
  SELECT * INTO p FROM source_scope_preview(lib, 'year_folders', 1997);
  PERFORM pg_temp.ok(p.hide_images = 2 AND p.hide_videos = 1 AND p.show_images = 0,
    format('going back would hide e, g and the video again (got %s)', p));
  UPDATE sources SET scope = 'year_folders', first_year = 1997 WHERE id = lib;
  PERFORM pg_temp.ok(NOT pg_temp.shown(fe) AND NOT pg_temp.shown(fg) AND NOT pg_temp.shown(fv) AND pg_temp.shown(fb2)
    AND NOT (SELECT in_scope FROM folders WHERE id = fam), 'back to year folders hides them again');
  UPDATE sources SET first_year = 2003 WHERE id = lib;
  PERFORM pg_temp.ok(pg_temp.shown(fa) AND NOT pg_temp.shown(fb2) AND NOT (SELECT in_scope FROM folders WHERE id = rng),
    'a later first year hides a range that starts earlier');
  UPDATE sources SET first_year = 1997 WHERE id = lib;
  PERFORM pg_temp.ok((SELECT count(*) FROM asset_files WHERE source_id = lib) = 11, 'nothing is deleted');

  -- The scope does not change while a scan of the source runs; another source's scan does not matter.
  INSERT INTO scan_runs (source_id) VALUES (lib) RETURNING id INTO run;
  PERFORM pg_temp.fails(format($q$UPDATE sources SET scope = 'everything', first_year = NULL WHERE id = %s$q$, lib), '55006',
    'not rescoped while scanned');
  PERFORM pg_temp.fails(format($q$UPDATE sources SET first_year = 2000 WHERE id = %s$q$, lib), '55006', 'nor its first year');
  UPDATE sources SET name = 'Pics' WHERE id = lib;
  PERFORM pg_temp.ok(true, 'a rename is fine while scanned');
  UPDATE scan_runs SET status = 'completed', finished_at = now() WHERE id = run;
  INSERT INTO scan_runs (source_id) VALUES (s2) RETURNING id INTO run;
  UPDATE sources SET first_year = 2000 WHERE id = lib;
  UPDATE sources SET first_year = 1997 WHERE id = lib;
  UPDATE scan_runs SET status = 'completed', finished_at = now() WHERE id = run;

  -- A removed source: its flags are kept up to date, and a preview of it changes nothing.
  UPDATE sources SET removed_at = now(), removed_by = u WHERE id = s2;
  UPDATE sources SET scope = 'year_folders', first_year = 1997 WHERE id = s2;
  PERFORM pg_temp.ok(NOT (SELECT in_scope FROM folders WHERE id = misc), 'the flag follows a removed source''s scope too');
  SELECT * INTO p FROM source_scope_preview(s2, 'everything', NULL);
  PERFORM pg_temp.ok(p = ROW(0::bigint, 0::bigint, 0::bigint, 0::bigint), 'a removed source shows nothing');
  UPDATE sources SET scope = 'everything', first_year = NULL, removed_at = NULL, removed_by = NULL WHERE id = s2;
  PERFORM pg_temp.ok(pg_temp.shown(fmisc), 'brought back with another scope in one change');

  -- New rows take the flag of their path at once (the scan inserts without it).
  INSERT INTO folders (parent_id, parent_path, name) VALUES (root1, '', 'Tenerife') RETURNING id INTO bad;
  PERFORM pg_temp.ok(NOT (SELECT in_scope FROM folders WHERE id = bad), 'a new folder outside the scope');
  PERFORM pg_temp.ok(NOT pg_temp.shown(pg_temp.new_file(pg_temp.new_asset('scope t'), bad, 't.jpg')), 'and its new file');
END $$;
ROLLBACK;
