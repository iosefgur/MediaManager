-- Which photos each scan added or changed, so users can be told and shown them
-- (docs/architecture.md, "New and changed photos from a scan").

-- Scans that ran before this migration recorded no photos; the API shows their photo counts as
-- unknown (null). New rows record them.
ALTER TABLE scan_runs ADD COLUMN photos_recorded boolean NOT NULL DEFAULT false;
ALTER TABLE scan_runs ALTER COLUMN photos_recorded SET DEFAULT true;

-- One row per photo (asset) that the scan created: 'added' is new content at a new path
-- (replaces_id null); 'changed' is new content at a known path, which took the place of an earlier
-- photo (replaces_id set, user data carried over). A new copy of a photo already in the library,
-- a move, a missing file, or a path overwritten with content the library already has creates no
-- photo and is not recorded. Insert with ON CONFLICT DO NOTHING: the first kind of a photo wins.
CREATE TABLE scan_assets (
  scan_run_id  bigint NOT NULL REFERENCES scan_runs ON DELETE CASCADE,
  asset_id     bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  kind         text NOT NULL CHECK (kind IN ('added', 'changed')),
  PRIMARY KEY (scan_run_id, asset_id)
);
-- The filter found_by_scans probes per photo; the primary key serves a range of scans.
CREATE INDEX scan_assets_asset ON scan_assets (asset_id, scan_run_id);

-- Only the running scan records, only photos created since it started, and the kind must match
-- replaces_id as the scan set it. Rows are facts and are never changed.
CREATE FUNCTION scan_assets_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_run scan_runs; v_asset assets;
BEGIN
  IF TG_OP = 'UPDATE' THEN
    RAISE EXCEPTION 'scan_assets rows cannot be changed' USING ERRCODE = 'restrict_violation';
  END IF;
  SELECT * INTO v_run FROM scan_runs WHERE id = NEW.scan_run_id;
  IF v_run.status IS DISTINCT FROM 'running' OR NOT v_run.photos_recorded THEN
    RAISE EXCEPTION 'only a running scan records photos' USING ERRCODE = 'check_violation';
  END IF;
  SELECT * INTO v_asset FROM assets WHERE id = NEW.asset_id;
  IF v_asset.created_at < v_run.started_at THEN
    RAISE EXCEPTION 'the photo is older than the scan' USING ERRCODE = 'check_violation';
  END IF;
  IF (NEW.kind = 'changed') IS DISTINCT FROM (v_asset.replaces_id IS NOT NULL) THEN
    RAISE EXCEPTION 'kind % does not match replaces_id', NEW.kind USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER scan_assets_guard BEFORE INSERT OR UPDATE ON scan_assets
  FOR EACH ROW EXECUTE FUNCTION scan_assets_guard();
