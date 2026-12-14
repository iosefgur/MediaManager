-- Offline places, and competing claims ("assertions") about each photo's date and location.
-- Triggers copy the winning claim to assets, so a human correction always wins.

CREATE TABLE places (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind          text NOT NULL CHECK (kind IN ('country', 'region', 'city', 'custom')),
  name          text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 200),
  name_he       text,
  parent_id     bigint REFERENCES places,
  country_code  text CHECK (country_code ~ '^[A-Z]{2}$'),
  lat           double precision NOT NULL CHECK (lat BETWEEN -90 AND 90),
  lon           double precision NOT NULL CHECK (lon BETWEEN -180 AND 180),
  population    integer,                        -- ranks search results
  geonames_id   bigint UNIQUE,                  -- NULL for places the family added
  created_by    bigint REFERENCES users,
  updated_at    timestamptz NOT NULL DEFAULT now(),
  revision      integer NOT NULL DEFAULT 1,
  search_key    text NOT NULL GENERATED ALWAYS AS (mm_search_key(name || ' ' || coalesce(name_he, ''))) STORED,
  CHECK ((kind = 'custom') = (geonames_id IS NULL)),
  CHECK ((kind = 'custom') = (created_by IS NOT NULL)),
  CHECK (parent_id <> id)
);
CREATE INDEX places_parent ON places (parent_id);
CREATE INDEX places_nearest ON places (lat, lon) WHERE kind IN ('city', 'custom');
CREATE INDEX places_search ON places USING gin (search_key gin_trgm_ops);
CREATE TRIGGER places_revision BEFORE UPDATE ON places FOR EACH ROW EXECUTE FUNCTION bump_revision();

ALTER TABLE assets ADD COLUMN place_id bigint REFERENCES places;
CREATE INDEX assets_place ON assets (place_id) WHERE place_id IS NOT NULL;

-- status: auto (read from the file or folder), confirmed (by a person), retracted (undone).
-- taken_at is truncated to its precision: a folder that gives only a day is stored as 00:00, 'day'.
CREATE TABLE asset_dates (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  asset_id    bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  source      text NOT NULL CHECK (source IN ('exif', 'xmp', 'file_name', 'folder', 'human')),
  taken_at    timestamp NOT NULL CHECK (taken_at >= '1800-01-01' AND taken_at < '2200-01-01'),
  precision   text NOT NULL CHECK (precision IN ('year', 'month', 'day', 'minute', 'second')),
  utc_offset_minutes smallint CHECK (utc_offset_minutes BETWEEN -840 AND 840),  -- if recorded
  status      text NOT NULL DEFAULT 'auto' CHECK (status IN ('auto', 'confirmed', 'retracted')),
  decided_by  bigint REFERENCES users,
  decided_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  CHECK (precision = 'second' OR taken_at = date_trunc(precision, taken_at)),
  CHECK ((source = 'human') = (status <> 'auto')),
  CHECK ((source = 'human') = (decided_by IS NOT NULL)),
  CHECK (decided_by IS NULL OR decided_at IS NOT NULL)
);
CREATE UNIQUE INDEX asset_dates_one_per_source ON asset_dates (asset_id, source) WHERE source <> 'human';
CREATE INDEX asset_dates_asset ON asset_dates (asset_id);

-- status: auto (GPS in the file), suggested (waiting for a person), confirmed, rejected (kept, so
-- it is not offered again), retracted (a person's own entry, undone).
CREATE TABLE asset_locations (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  asset_id    bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  source      text NOT NULL CHECK (source IN ('exif_gps', 'xmp', 'nearby_photos', 'folder_name', 'human')),
  lat         double precision CHECK (lat BETWEEN -90 AND 90),
  lon         double precision CHECK (lon BETWEEN -180 AND 180),
  place_id    bigint REFERENCES places,
  status      text NOT NULL CHECK (status IN ('auto', 'suggested', 'confirmed', 'rejected', 'retracted')),
  confidence  real CHECK (confidence BETWEEN 0 AND 1),
  evidence    jsonb,                            -- why it was suggested, e.g. nearby asset ids
  decided_by  bigint REFERENCES users,
  decided_at  timestamptz,
  batch_id    bigint REFERENCES audit_log,      -- the bulk change that wrote it, for undo
  created_at  timestamptz NOT NULL DEFAULT now(),
  CHECK ((lat IS NULL) = (lon IS NULL)),
  CHECK (lat IS NOT NULL OR place_id IS NOT NULL),
  CHECK (NOT (lat = 0 AND lon = 0)),            -- cameras write 0,0 when they have no fix
  CHECK (CASE WHEN source IN ('exif_gps', 'xmp') THEN status IN ('auto', 'rejected')
              WHEN source = 'human' THEN status IN ('confirmed', 'retracted')
              ELSE place_id IS NOT NULL AND status IN ('suggested', 'confirmed', 'rejected') END),
  CHECK ((status IN ('confirmed', 'rejected', 'retracted')) = (decided_by IS NOT NULL)),
  CHECK (decided_by IS NULL OR decided_at IS NOT NULL)
);
CREATE UNIQUE INDEX asset_locations_one_per_file_source ON asset_locations (asset_id, source)
  WHERE source IN ('exif_gps', 'xmp');
CREATE UNIQUE INDEX asset_locations_suggest_once ON asset_locations (asset_id, place_id)
  WHERE source IN ('nearby_photos', 'folder_name');
CREATE INDEX asset_locations_asset ON asset_locations (asset_id);
CREATE INDEX asset_locations_open ON asset_locations (id) WHERE status = 'suggested';
CREATE INDEX asset_locations_batch ON asset_locations (batch_id) WHERE batch_id IS NOT NULL;

CREATE TRIGGER asset_dates_protect BEFORE UPDATE OR DELETE ON asset_dates
  FOR EACH ROW WHEN (pg_trigger_depth() = 0)    -- cascades from assets are allowed
  EXECUTE FUNCTION protect_human_decision('taken_at', 'precision', 'status', 'decided_by');
CREATE TRIGGER asset_locations_protect BEFORE UPDATE OR DELETE ON asset_locations
  FOR EACH ROW WHEN (pg_trigger_depth() = 0)
  EXECUTE FUNCTION protect_human_decision('lat', 'lon', 'place_id', 'status', 'decided_by');

-- Order: latest human entry, then exif, xmp, file name, folder.
CREATE FUNCTION apply_asset_date() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_asset bigint := CASE WHEN TG_OP = 'DELETE' THEN OLD.asset_id ELSE NEW.asset_id END;
        d asset_dates;
BEGIN
  SELECT * INTO d FROM asset_dates WHERE asset_id = v_asset AND status <> 'retracted'
  ORDER BY (status = 'confirmed') DESC, decided_at DESC NULLS LAST,
           array_position(ARRAY['exif', 'xmp', 'file_name', 'folder'], source), id DESC
  LIMIT 1;
  UPDATE assets SET taken_at = d.taken_at, taken_precision = d.precision, taken_source = d.source,
                    revision = revision + 1
  WHERE id = v_asset
    AND (taken_at, taken_precision, taken_source) IS DISTINCT FROM (d.taken_at, d.precision, d.source);
  RETURN NULL;
END $$;
CREATE TRIGGER asset_dates_apply AFTER INSERT OR UPDATE OR DELETE ON asset_dates
  FOR EACH ROW EXECUTE FUNCTION apply_asset_date();

-- Order: latest confirmed entry, then exif_gps, xmp. Suggestions never take effect.
CREATE FUNCTION apply_asset_location() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE v_asset bigint := CASE WHEN TG_OP = 'DELETE' THEN OLD.asset_id ELSE NEW.asset_id END;
        l asset_locations; v_lat double precision; v_lon double precision; v_approx boolean;
BEGIN
  SELECT * INTO l FROM asset_locations WHERE asset_id = v_asset AND status IN ('confirmed', 'auto')
  ORDER BY (status = 'confirmed') DESC, decided_at DESC NULLS LAST,
           array_position(ARRAY['exif_gps', 'xmp'], source), id DESC
  LIMIT 1;
  IF FOUND THEN
    v_lat := l.lat; v_lon := l.lon; v_approx := l.lat IS NULL;
    IF v_approx THEN
      SELECT p.lat, p.lon INTO v_lat, v_lon FROM places p WHERE p.id = l.place_id;
    END IF;
  END IF;
  UPDATE assets SET lat = v_lat, lon = v_lon, location_is_approximate = v_approx,
                    place_id = l.place_id, location_source = l.source, revision = revision + 1
  WHERE id = v_asset
    AND (lat, lon, location_is_approximate, place_id, location_source)
        IS DISTINCT FROM (v_lat, v_lon, v_approx, l.place_id, l.source);
  RETURN NULL;
END $$;
CREATE TRIGGER asset_locations_apply AFTER INSERT OR UPDATE OR DELETE ON asset_locations
  FOR EACH ROW EXECUTE FUNCTION apply_asset_location();

-- Correcting a place's coordinates moves the photos that were located only by that place.
CREATE FUNCTION places_moved() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  UPDATE assets SET lat = NEW.lat, lon = NEW.lon, revision = revision + 1
  WHERE place_id = NEW.id AND location_is_approximate;
  RETURN NULL;
END $$;
CREATE TRIGGER places_moved AFTER UPDATE OF lat, lon ON places
  FOR EACH ROW WHEN ((OLD.lat, OLD.lon) IS DISTINCT FROM (NEW.lat, NEW.lon))
  EXECUTE FUNCTION places_moved();

CREATE FUNCTION assets_effective_readonly() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'write asset_dates or asset_locations, not the effective columns of assets'
    USING ERRCODE = 'restrict_violation';
END $$;
CREATE TRIGGER assets_effective_readonly_update
  BEFORE UPDATE OF taken_at, taken_precision, taken_source, lat, lon, location_is_approximate,
                   location_source, place_id ON assets
  FOR EACH ROW WHEN (pg_trigger_depth() = 0) EXECUTE FUNCTION assets_effective_readonly();
CREATE TRIGGER assets_effective_readonly_insert BEFORE INSERT ON assets
  FOR EACH ROW WHEN (pg_trigger_depth() = 0
    AND num_nonnulls(NEW.taken_at, NEW.taken_precision, NEW.taken_source, NEW.lat, NEW.lon,
                     NEW.location_is_approximate, NEW.location_source, NEW.place_id) > 0)
  EXECUTE FUNCTION assets_effective_readonly();
