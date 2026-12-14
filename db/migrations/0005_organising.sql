-- Tags, ratings and favourites, sets, saved views.

-- One namespace: a tag name exists once, whatever produced it. kind only groups tags for display.
CREATE TABLE tags (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name        text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 100),
  kind        text NOT NULL DEFAULT 'general'
              CHECK (kind IN ('general', 'object', 'scene', 'season', 'time_of_day', 'event')),
  search_key  text COLLATE "C" NOT NULL GENERATED ALWAYS AS (mm_search_key(name)) STORED UNIQUE,
  created_by  bigint REFERENCES users,          -- NULL when made by a rule or a model
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  revision    integer NOT NULL DEFAULT 1
);
CREATE INDEX tags_search ON tags USING gin (search_key gin_trgm_ops);
CREATE TRIGGER tags_revision BEFORE UPDATE ON tags FOR EACH ROW EXECUTE FUNCTION bump_revision();

-- One row per photo and tag, so a decision cannot be bypassed by a second row. "Removing" a tag
-- sets it to 'rejected'; reprocessing may only touch rows where decided_by IS NULL.
CREATE TABLE asset_tags (
  asset_id    bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  tag_id      bigint NOT NULL REFERENCES tags ON DELETE CASCADE,
  source      text NOT NULL CHECK (source IN ('rule', 'metadata', 'ai', 'human')),
  status      text NOT NULL CHECK (status IN ('auto', 'confirmed', 'rejected')),
  model_id    bigint REFERENCES ai_models,
  confidence  real CHECK (confidence BETWEEN 0 AND 1),
  decided_by  bigint REFERENCES users,
  decided_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (asset_id, tag_id),
  CHECK ((source = 'ai') = (model_id IS NOT NULL)),
  CHECK (source <> 'human' OR status <> 'auto'),
  CHECK ((status = 'auto') = (decided_by IS NULL)),
  CHECK (decided_by IS NULL OR decided_at IS NOT NULL)
);
CREATE INDEX asset_tags_tag ON asset_tags (tag_id, asset_id) WHERE status <> 'rejected';
CREATE TRIGGER asset_tags_protect BEFORE UPDATE OR DELETE ON asset_tags
  FOR EACH ROW WHEN (pg_trigger_depth() = 0)
  EXECUTE FUNCTION protect_human_decision('asset_id', 'tag_id', 'status', 'decided_by');

CREATE TABLE user_asset_state (
  user_id       bigint NOT NULL REFERENCES users,
  asset_id      bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  rating        smallint CHECK (rating BETWEEN 1 AND 5),   -- NULL means not rated
  is_favourite  boolean NOT NULL DEFAULT false,
  updated_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, asset_id)
);
CREATE INDEX user_asset_state_asset ON user_asset_state (asset_id);

-- private: only the owner. shared: everybody views it and adds or removes photos; only the owner
-- or the admin renames it, deletes it or changes its visibility. The API enforces this.
CREATE TABLE sets (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  owner_id        bigint NOT NULL REFERENCES users,
  name            text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 200),
  description     text NOT NULL DEFAULT '',
  visibility      text NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'shared')),
  cover_asset_id  bigint REFERENCES assets ON DELETE SET NULL,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  revision        integer NOT NULL DEFAULT 1
);
CREATE INDEX sets_owner ON sets (owner_id);
CREATE TRIGGER sets_revision BEFORE UPDATE ON sets FOR EACH ROW EXECUTE FUNCTION bump_revision();

CREATE TABLE set_items (
  set_id    bigint NOT NULL REFERENCES sets ON DELETE CASCADE,
  asset_id  bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  position  integer NOT NULL,                   -- order by (position, asset_id)
  added_by  bigint NOT NULL REFERENCES users,
  added_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (set_id, asset_id)
);
CREATE INDEX set_items_asset ON set_items (asset_id);

CREATE TABLE saved_views (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  owner_id    bigint NOT NULL REFERENCES users,
  name        text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 200),
  visibility  text NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'shared')),
  filter      jsonb NOT NULL CHECK (jsonb_typeof(filter) = 'object'),   -- AssetFilter in openapi.yaml
  sort        text NOT NULL DEFAULT 'taken_desc'
              CHECK (sort IN ('taken_desc', 'taken_asc', 'added_desc', 'name_asc')),
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  revision    integer NOT NULL DEFAULT 1
);
CREATE INDEX saved_views_owner ON saved_views (owner_id);
CREATE TRIGGER saved_views_revision BEFORE UPDATE ON saved_views
  FOR EACH ROW EXECUTE FUNCTION bump_revision();
