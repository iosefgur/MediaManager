\ir helpers.sql
BEGIN;
DO $$
DECLARE y bigint; m bigint; o bigint; o2 bigint; deep bigint; a bigint; b bigint; c bigint; f bigint;
        r record;
BEGIN
  PERFORM pg_temp.ok(mm_in_originals('2015/07/[Originals]') AND mm_in_originals('[ORIGINALS]/x')
    AND mm_in_originals('2015/[originals]/a/b'), '[Originals] anywhere in the path, any case');
  PERFORM pg_temp.ok(NOT mm_in_originals('2015/[Originals] old') AND NOT mm_in_originals('2015/x[Originals]')
    AND NOT mm_in_originals(NULL) AND NOT mm_in_originals(''), 'only a whole component counts');

  y := pg_temp.new_folder('', '2015');
  m := pg_temp.new_folder('2015', '07');
  o := pg_temp.new_folder('2015/07', '[Originals]');
  deep := pg_temp.new_folder('2015/07/[originals]', 'sub');
  o2 := pg_temp.new_folder('2015', '[ORIGINALS]');
  PERFORM pg_temp.ok((SELECT in_originals FROM folders WHERE id = deep), 'a folder below [Originals] is hidden');
  PERFORM pg_temp.ok(NOT (SELECT in_originals FROM folders WHERE id = m), 'a month folder is not hidden');

  a := pg_temp.new_asset('a'); b := pg_temp.new_asset('b', a); c := pg_temp.new_asset('c');
  PERFORM pg_temp.new_file(b, m, 'IMG_1.JPG');          -- edited photo
  f := pg_temp.new_file(a, o, 'IMG_1.JPG');              -- its original, hidden
  PERFORM pg_temp.new_file(a, deep, 'IMG_1.JPG');
  PERFORM pg_temp.new_file(c, m, 'IMG_2.JPG');           -- the same photo twice in one folder
  PERFORM pg_temp.new_file(c, m, 'IMG_2 copy.JPG');
  PERFORM pg_temp.new_file(c, y, 'IMG_2.JPG');           -- and once in the year folder
  UPDATE asset_files SET byte_size = 5000 WHERE folder_id = y;
  PERFORM pg_temp.new_file(pg_temp.new_asset('d'), m, 'IMG_3.JPG');
  UPDATE asset_files SET status = 'missing', missing_since = now() WHERE file_name = 'IMG_3.JPG';
  PERFORM pg_temp.ok((SELECT in_originals FROM asset_files WHERE id = f), 'a file in [Originals] is hidden');

  SELECT * INTO r FROM folder_children(1) WHERE id = y;
  PERFORM pg_temp.ok((SELECT count(*) FROM folder_children(1)) = 1, 'the root lists the year once');
  PERFORM pg_temp.ok(r.folder_count = 1, 'hidden subfolders are not counted');
  PERFORM pg_temp.ok(r.asset_count = 1, 'one photo directly in the year');
  PERFORM pg_temp.ok(r.total_file_count = 4 AND r.total_bytes = 8000,
    format('files of the whole year, each copy, no hidden or missing ones (got %s, %s)', r.total_file_count, r.total_bytes));
  SELECT * INTO r FROM folder_children(y) WHERE id = m;
  PERFORM pg_temp.ok((SELECT count(*) FROM folder_children(y)) = 1, '[ORIGINALS] is not listed');
  PERFORM pg_temp.ok(r.folder_count = 0 AND r.asset_count = 2 AND r.total_file_count = 3 AND r.total_bytes = 3000,
    'month: two photos, three files');
  PERFORM pg_temp.ok((SELECT count(*) FROM folder_children(m)) = 0, '[Originals] is not listed');
  SELECT * INTO r FROM folder_children(o2) LIMIT 1;
  PERFORM pg_temp.ok(NOT FOUND, 'an empty folder has no children');

  -- Renaming the folder shows its files again: the flags follow the paths.
  UPDATE folders SET name = 'kept' WHERE id = o;
  PERFORM pg_temp.ok(NOT (SELECT in_originals FROM asset_files WHERE id = f), 'the flag follows a rename');
  PERFORM pg_temp.ok(NOT (SELECT in_originals FROM folders WHERE id = deep), 'and reaches folders below');
  PERFORM pg_temp.ok((SELECT total_file_count FROM folder_children(1) WHERE id = y) = 6, 'now counted');
END $$;
ROLLBACK;
