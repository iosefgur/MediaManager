-- Runs on a database migrated up to 0020 and is committed: the library (year folders from 1997)
-- with files in a year folder, a range folder, a non-year folder and at its root, and a second
-- source that takes everything. 0021_after.sql checks the flags 0021 sets. All data is synthetic.
\ir ../helpers.sql
DO $$
DECLARE lib bigint; root1 bigint; s2 bigint; root2 bigint; y bigint; rng bigint; fam bigint; misc bigint;
        a bigint; b bigint; c bigint;
BEGIN
  SELECT id INTO lib FROM sources;
  UPDATE sources SET path = '\\nas\family\Pics', path_key = '//nas/family/pics' WHERE id = lib;
  root1 := (SELECT id FROM folders WHERE parent_id IS NULL AND source_id = lib);
  y := pg_temp.new_folder('', '2015');
  rng := pg_temp.new_folder('', '2002-2003');
  fam := pg_temp.new_folder('', 'Family');
  a := pg_temp.new_asset('upgrade scope a');
  b := pg_temp.new_asset('upgrade scope b');
  c := pg_temp.new_asset('upgrade scope c');
  PERFORM pg_temp.new_file(a, y, 'a.jpg');
  PERFORM pg_temp.new_file(b, rng, 'b.jpg');
  PERFORM pg_temp.new_file(c, fam, 'c.jpg');
  PERFORM pg_temp.new_file(c, root1, 'c.jpg');
  INSERT INTO sources (name, path, path_key) VALUES ('Upgrade scans', 'D:\UpgradeScans', 'd:/upgradescans') RETURNING id INTO s2;
  root2 := (SELECT id FROM folders WHERE parent_id IS NULL AND source_id = s2);
  INSERT INTO folders (parent_id, parent_path, name) VALUES (root2, '', 'Misc') RETURNING id INTO misc;
  PERFORM pg_temp.new_file(a, misc, 'a.jpg');
END $$;
