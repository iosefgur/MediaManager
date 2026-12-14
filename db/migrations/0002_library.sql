-- Scans, folders, assets (content) and asset_files (locations).

CREATE TABLE scan_runs (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  status          text NOT NULL DEFAULT 'running'
                  CHECK (status IN ('running', 'completed', 'failed', 'cancelled')),
  folder_id       bigint,                       -- NULL means the whole library
  cursor          text,                         -- last folder finished, for resuming
  started_by      bigint REFERENCES users,      -- NULL for the schedule
  allow_mass_missing boolean NOT NULL DEFAULT false,
  files_seen      integer NOT NULL DEFAULT 0,
  files_added     integer NOT NULL DEFAULT 0,
  files_changed   integer NOT NULL DEFAULT 0,
  files_moved     integer NOT NULL DEFAULT 0,
  files_missing   integer NOT NULL DEFAULT 0,
  files_failed    integer NOT NULL DEFAULT 0,
  error           text,
  started_at      timestamptz NOT NULL DEFAULT now(),
  finished_at     timestamptz,
  CHECK ((status = 'running') = (finished_at IS NULL))
);
CREATE UNIQUE INDEX scan_runs_one_running ON scan_runs ((true)) WHERE status = 'running';

CREATE TABLE scan_issues (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  scan_run_id    bigint NOT NULL REFERENCES scan_runs ON DELETE CASCADE,
  relative_path  text NOT NULL,
  code           text NOT NULL CHECK (code IN
                 ('unreadable', 'empty', 'unsupported_name', 'path_collision', 'corrupt_image')),
  detail         text
);
CREATE INDEX scan_issues_run ON scan_issues (scan_run_id, id);

-- The path columns are generated, and renames cascade to subfolders and files, so a folder rename
-- is one UPDATE of name (or parent_id and parent_path).
CREATE TABLE folders (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  parent_id      bigint,
  parent_path    text,
  name           text NOT NULL,
  relative_path  text NOT NULL GENERATED ALWAYS AS (mm_join_path(parent_path, name)) STORED,
  path_key       text COLLATE "C" NOT NULL
                 GENERATED ALWAYS AS (mm_path_key(mm_join_path(parent_path, name))) STORED UNIQUE,
  is_originals   boolean NOT NULL GENERATED ALWAYS AS (lower(name) = '[originals]') STORED,
  UNIQUE (id, relative_path),
  FOREIGN KEY (parent_id, parent_path) REFERENCES folders (id, relative_path) ON UPDATE CASCADE,
  CHECK ((parent_id IS NULL) = (parent_path IS NULL)),
  CHECK (CASE WHEN parent_id IS NULL THEN name = '' ELSE mm_valid_name(name) END)
);
CREATE INDEX folders_parent ON folders (parent_id);
INSERT INTO folders (name) VALUES ('');  -- the library root
ALTER TABLE scan_runs ADD FOREIGN KEY (folder_id) REFERENCES folders ON DELETE SET NULL;

-- Content. Date and location columns are the effective values, maintained by triggers from
-- asset_dates and asset_locations (0004); never write them directly.
CREATE TABLE assets (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  asset_type        text NOT NULL DEFAULT 'image'
                    CONSTRAINT assets_asset_type_check CHECK (asset_type IN ('image')),
  content_hash      bytea NOT NULL UNIQUE CHECK (octet_length(content_hash) = 32),  -- BLAKE3
  byte_size         bigint NOT NULL CHECK (byte_size > 0),
  mime_type         text NOT NULL,
  width             integer CHECK (width > 0),      -- as displayed, after EXIF orientation
  height            integer CHECK (height > 0),
  orientation       smallint NOT NULL DEFAULT 1 CHECK (orientation BETWEEN 1 AND 8),
  camera_make       text,
  camera_model      text,
  lens_model        text,
  iso               integer,
  f_number          real,
  exposure_seconds  real,
  focal_length_mm   real,
  -- "Made from": the source still exists as a separate photo.
  derived_from_id   bigint REFERENCES assets,
  derivation_kind   text CHECK (derivation_kind IN ('earlier_edit', 'external_edit', 'generative')),
  -- "Took the place of": an outside program overwrote the file that held the older content.
  replaces_id       bigint REFERENCES assets,
  taken_at          timestamp,                      -- local wall-clock time at the camera
  taken_precision   text,
  taken_source      text,
  lat               double precision,
  lon               double precision,
  location_is_approximate boolean,                  -- true when only the place is known
  location_source   text,
  revision          integer NOT NULL DEFAULT 1,     -- changes with the effective date or location
  metadata_at       timestamptz,
  previews_at       timestamptz,
  created_at        timestamptz NOT NULL DEFAULT now(),
  CHECK ((derived_from_id IS NULL) = (derivation_kind IS NULL)),
  CHECK (derived_from_id <> id),
  CHECK (replaces_id <> derived_from_id)
);
CREATE INDEX assets_timeline ON assets (taken_at DESC NULLS LAST, id DESC);
CREATE INDEX assets_map ON assets (lat, lon) WHERE lat IS NOT NULL;
CREATE INDEX assets_derived ON assets (derived_from_id) WHERE derived_from_id IS NOT NULL;
CREATE INDEX assets_replaces ON assets (replaces_id) WHERE replaces_id IS NOT NULL;

CREATE FUNCTION assets_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE' THEN
    IF NEW.content_hash <> OLD.content_hash THEN
      RAISE EXCEPTION 'content_hash is immutable' USING ERRCODE = 'restrict_violation';
    END IF;
    -- Set on insert only (a new row cannot close a loop); may later be cleared.
    IF NEW.replaces_id IS NOT NULL AND NEW.replaces_id IS DISTINCT FROM OLD.replaces_id THEN
      RAISE EXCEPTION 'replaces_id can only be set on insert' USING ERRCODE = 'restrict_violation';
    END IF;
  END IF;
  IF NEW.derived_from_id IS NOT NULL AND EXISTS (
    WITH RECURSIVE up (id) AS (
      SELECT NEW.derived_from_id
      UNION
      SELECT a.derived_from_id FROM up JOIN assets a ON a.id = up.id WHERE a.derived_from_id IS NOT NULL
    ) SELECT 1 FROM up WHERE up.id = NEW.id) THEN
    RAISE EXCEPTION 'derived_from_id would form a loop' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER assets_guard BEFORE INSERT OR UPDATE OF content_hash, derived_from_id, replaces_id
  ON assets FOR EACH ROW EXECUTE FUNCTION assets_guard();

-- Locations. path_key is unique over present and missing rows: to place a file on a path held by
-- a missing row, reuse or delete that row in the same transaction.
CREATE TABLE asset_files (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  asset_id       bigint NOT NULL REFERENCES assets,
  folder_id      bigint NOT NULL,
  folder_path    text NOT NULL,                  -- copy of folders.relative_path, kept by the FK
  file_name      text NOT NULL CHECK (mm_valid_name(file_name)),
  relative_path  text NOT NULL GENERATED ALWAYS AS (mm_join_path(folder_path, file_name)) STORED,
  path_key       text COLLATE "C" NOT NULL
                 GENERATED ALWAYS AS (mm_path_key(mm_join_path(folder_path, file_name))) STORED UNIQUE,
  byte_size      bigint NOT NULL CHECK (byte_size > 0),
  mtime_ns       bigint NOT NULL,                -- with byte_size: skip hashing unchanged files
  status         text NOT NULL DEFAULT 'present' CHECK (status IN ('present', 'missing')),
  missing_since  timestamptz,
  last_scan_id   bigint REFERENCES scan_runs ON DELETE SET NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  revision       integer NOT NULL DEFAULT 1,     -- changes with the path, content or status
  FOREIGN KEY (folder_id, folder_path) REFERENCES folders (id, relative_path) ON UPDATE CASCADE,
  CHECK ((status = 'missing') = (missing_since IS NOT NULL))
);
CREATE INDEX asset_files_asset ON asset_files (asset_id);
CREATE INDEX asset_files_folder ON asset_files (folder_id);
CREATE INDEX asset_files_search ON asset_files USING gin (mm_search_key(relative_path) gin_trgm_ops);
CREATE TRIGGER asset_files_revision
  BEFORE UPDATE OF asset_id, folder_id, folder_path, file_name, status ON asset_files
  FOR EACH ROW EXECUTE FUNCTION bump_revision();
